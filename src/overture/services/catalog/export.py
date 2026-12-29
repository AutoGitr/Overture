"""Export drafts and saved selections as OvertureDB source files."""

lazy import json
lazy from pathlib import Path
lazy from zipfile import ZIP_DEFLATED, ZipFile

lazy from sqlalchemy.orm import selectinload
lazy from sqlmodel import col, select

lazy from overture.catalog_contract.contract import (
    IDENTITY_FIELDS,
    Entry,
    Identity,
    SeasonEntry,
    catalog_art_url,
    consistent_poster_problem,
    entry_identities,
    entry_repo_path,
    theme_length_problem,
    validate_entry,
)
lazy from overture.db.ledger import read_asset
lazy from overture.db.models.asset import Asset
lazy from overture.db.models.catalog import CatalogDraft
lazy from overture.db.models.media_collection import MediaCollection
lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.models.season import Season
lazy from overture.db.session import PAGE_SIZE, Database
lazy from overture.db.tables import related
lazy from overture.domain import (
    CatalogMediaType,
    CollectionPosterStyle,
    MediaType,
    ServerAsset,
    ThemeRunSource,
)
lazy from overture.repositories.catalog import CatalogRepository
lazy from overture.repositories.catalog_drafts import CatalogDraftRepository
lazy from overture.repositories.collections import CollectionRepository
lazy from overture.repositories.copies import not_removed
lazy from overture.services.catalog.entries import COLLECTION_POSTER_FIELD
lazy from overture.services.served import ServedFile
lazy from overture.utils.errors import InvalidRequestError
lazy from overture.utils.temporary import operation_directory
lazy from overture.utils.threads import owned_thread

#: The export summary in the archive; the bulk import reads only its JSON files.
REPORT_NAME = "EXPORT-REPORT.txt"


def _art(
    label: str,
    url: str | None,
    refused: list[str],
    *,
    style: CollectionPosterStyle | None = None,
) -> str | None:
    """A selected link in its catalog form, or None with the reason in *refused*."""
    if not url:
        return None
    try:
        link = catalog_art_url(url)
    except ValueError as exc:
        refused.append(f"{label}: {exc}")
        return None
    if style not in {None, CollectionPosterStyle.INDIVIDUAL} and (
        problem := consistent_poster_problem(link)
    ):
        refused.append(f"{label}: {problem}")
        return None
    return link


def _theme(owner: MediaItem | MediaCollection, refused: list[str]) -> str | None:
    """The chosen theme, or None with the reason in *refused* for its length."""
    theme = read_asset(owner, ServerAsset.THEME)
    if (
        theme.youtube_id is not None
        and theme.youtube_duration is not None
        and (problem := theme_length_problem(theme.youtube_duration))
    ):
        refused.append(f"Theme: {problem}")
        return None
    return theme.youtube_id


def item_contribution(item: MediaItem) -> tuple[Entry | None, list[str]]:
    """Return a library item's selections as a catalog entry, if it has any.

    With it comes a summary line for each selection OvertureDB would refuse,
    which the entry leaves out.
    """
    refused: list[str] = []
    poster = _art("Poster", read_asset(item, ServerAsset.POSTER).url, refused)
    background = _art(
        "Background", read_asset(item, ServerAsset.BACKGROUND).url, refused
    )
    theme = _theme(item, refused)
    seasons: list[SeasonEntry] = [
        {"season_num": season.season_num, "poster_url": url}
        for season in sorted(item.seasons, key=lambda season: season.season_num)
        if (
            url := _art(
                f"Season {season.season_num} poster",
                read_asset(season, ServerAsset.SEASON_POSTER).url,
                refused,
            )
        )
    ]
    left_out = [f"{item.title}: {line}" for line in refused]
    if not (poster or background or theme or seasons):
        return None, left_out
    entry: Entry = {
        "media_type": item.media_type.value,
        "title": item.title,
        "year": item.year,
        "tmdb_id": item.tmdb_id,
        "tvdb_id": item.tvdb_id,
        "imdb_id": item.imdb_id,
        "poster_url": poster,
        "background_url": background,
        "youtube_id_overturedb": theme,
        "youtube_id_themerrdb": None,
    }
    if item.media_type is MediaType.SHOW:
        entry["seasons"] = seasons
    return entry, left_out


def collection_contribution(
    collection: MediaCollection, catalog: Entry | None
) -> tuple[Entry | None, list[str]]:
    """Return a matched collection's art and theme as a catalog entry, if any.

    With it comes a summary line for each selection OvertureDB would refuse.
    The poster goes in the field of the style it was selected as. A ThemerrDB
    theme is not OvertureDB's to take, so it is left out.
    """
    if collection.tmdb_collection_id is None:
        return None, []
    refused: list[str] = []
    slot = read_asset(collection, ServerAsset.POSTER)
    poster = _art("Poster", slot.url, refused, style=slot.poster_style)
    background = _art(
        "Background", read_asset(collection, ServerAsset.BACKGROUND).url, refused
    )
    chosen = read_asset(collection, ServerAsset.THEME)
    from_themerrdb = chosen.theme_found_by is ThemeRunSource.THEMERRDB or (
        catalog is not None and chosen.youtube_id == catalog["youtube_id_themerrdb"]
    )
    theme = None if from_themerrdb else _theme(collection, refused)
    left_out = [f"{collection.title}: {line}" for line in refused]
    if not (poster or background or theme):
        return None, left_out
    entry: Entry = {
        "media_type": "collection",
        "title": catalog["title"] if catalog else collection.title,
        "tmdb_id": collection.tmdb_collection_id,
        "poster_url_individual": None,
        "poster_url_matte": None,
        "poster_url_overlay": None,
        "background_url": background,
        "youtube_id_overturedb": theme,
        "youtube_id_themerrdb": None,
    }
    if slot.poster_style:
        entry[COLLECTION_POSTER_FIELD[slot.poster_style]] = poster
    return entry, left_out


def _write_archive(
    target: Path, drafts: list[CatalogDraft], entries: list[Entry], left_out: list[str]
) -> None:
    """Write each valid entry to *target*, and a report of what is left out.

    A draft takes precedence over library selections of any title it names, by
    the entry it changes or the identifiers it gives. One the contract refuses
    leaves its title to them.

    Raises:
        InvalidRequestError: When two different entries claim one identity.
    """
    drafted: set[Identity] = set()
    claimed: set[Identity] = set()
    files: dict[str, str] = {}

    def add(entry: Entry) -> None:
        path = entry_repo_path(entry)
        content = json.dumps(entry, ensure_ascii=False, indent=2) + "\n"
        if files.get(path) == content:
            return
        identities = entry_identities(entry)
        if not claimed.isdisjoint(identities):
            raise InvalidRequestError(
                "Resolve conflicting library selections before exporting"
            )
        claimed.update(identities)
        files[path] = content

    for draft in drafts:
        try:
            add(validate_entry(draft.entry))
        except ValueError as exc:
            left_out.append(f"Draft of {draft.entry['title']}: {exc}")
            continue
        drafted.update(entry_identities(draft.entry))
        drafted.update(
            (draft.media_type.value, name, value)
            for name in IDENTITY_FIELDS
            if (value := getattr(draft, name)) is not None
        )
    for entry in entries:
        try:
            validate_entry(entry)
        except ValueError as exc:
            left_out.append(f"{entry['title']}: {exc}")
            continue
        if drafted.isdisjoint(entry_identities(entry)):
            add(entry)
    with ZipFile(target, "w", compression=ZIP_DEFLATED) as archive:
        for path, content in files.items():
            archive.writestr(path, content)
        if left_out:
            archive.writestr(
                REPORT_NAME,
                "Left out of this export:\n"
                + "".join(f"- {line}\n" for line in left_out),
            )


async def export_selections(database: Database, directory: Path) -> Path:
    """Page detached selections; never keep a session during archive I/O.

    Drafts made in the catalog view go first, then library selections, then
    the themes chosen for matched collections.
    """
    contributions: list[tuple[Entry | None, list[str]]] = []
    async with database.read_session() as session:
        drafts = await CatalogDraftRepository(session).list_all()
    after = 0
    while True:
        async with database.read_session() as session:
            items = list(
                (
                    await session.exec(
                        select(MediaItem)
                        .where(
                            not_removed(),
                            col(MediaItem.id) > after,
                        )
                        .options(
                            selectinload(related(MediaItem.assets)).raiseload(
                                related(Asset.deliveries)
                            ),
                            selectinload(related(MediaItem.seasons))
                            .selectinload(related(Season.assets))
                            .raiseload(related(Asset.deliveries)),
                        )
                        .order_by(col(MediaItem.id))
                        .limit(PAGE_SIZE)
                    )
                ).all()
            )
        if not items:
            break
        contributions.extend(item_contribution(item) for item in items)
        after = items[-1].id or after
    async with database.read_session() as session:
        collections = await CollectionRepository(session).list_all()
        catalog = await CatalogRepository(session).by_tmdb_id(
            CatalogMediaType.COLLECTION,
            {row.tmdb_collection_id for row in collections if row.tmdb_collection_id},
        )
    contributions.extend(
        collection_contribution(row, catalog.get(row.tmdb_collection_id or 0))
        for row in collections
    )
    target = directory / "overturedb-selections.zip"
    await owned_thread(
        _write_archive,
        target,
        drafts,
        [entry for entry, _ in contributions if entry is not None],
        [line for _, lines in contributions for line in lines],
    )
    return target


async def export_archive(database: Database, config_dir: Path) -> ServedFile:
    """Export saved selections as a zip archive, without holding it in memory.

    The archive's operation directory goes once it is sent.
    """
    directory = operation_directory(config_dir)
    try:
        path = await export_selections(database, Path(directory.name))
        return ServedFile(
            path, "application/zip", filename=path.name, cleanup=directory.cleanup
        )
    except BaseException:
        await owned_thread(directory.cleanup)
        raise
