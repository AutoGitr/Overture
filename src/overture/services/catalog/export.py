"""Export drafts and saved selections as OvertureDB source files."""

lazy import json
lazy import sqlite3
lazy from pathlib import Path
lazy from tempfile import TemporaryDirectory
lazy from typing import Any, cast, override
lazy from zipfile import ZIP_DEFLATED, ZipFile

lazy from fastapi.responses import FileResponse
lazy from sqlalchemy.orm import QueryableAttribute, selectinload
lazy from sqlmodel import col, select
lazy from starlette.types import Receive, Scope, Send

lazy from overture.catalog_contract.contract import (
    COLLECTION_POSTER_FIELDS,
    catalog_art_url,
    consistent_poster_problem,
    entry_identities,
    entry_repo_path,
    theme_length_problem,
    validate_entry,
)
lazy from overture.db.ledger import read_asset
lazy from overture.db.models.asset import Asset, AssetDelivery
lazy from overture.db.models.catalog import CatalogCollection, CatalogDraft
lazy from overture.db.models.media_collection import MediaCollection
lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.models.season import Season
lazy from overture.db.session import PAGE_SIZE, Database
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
lazy from overture.services.catalog.entries import collection_poster_field
lazy from overture.utils.art_urls import art_refusals
lazy from overture.utils.errors import InvalidRequestError
lazy from overture.utils.scratch import scratch_database
lazy from overture.utils.temporary import OperationDirectory
lazy from overture.utils.threads import owned_thread


def _initialize(directory: Path) -> None:
    with scratch_database(directory / "export.sqlite") as connection:
        connection.executescript(
            "CREATE TABLE files (path TEXT PRIMARY KEY, content TEXT); "
            "CREATE TABLE identities (media TEXT, provider TEXT, value TEXT, "
            "drafted INTEGER, PRIMARY KEY(media, provider, value));"
        )


def _catalog_art_url(url: str | None) -> str | None:
    """Return a saved selection in its catalog form, or None outside the catalog."""
    if not url:
        return None
    try:
        return catalog_art_url(url)
    except ValueError:
        return None


def _theme_problem(owner: MediaItem | MediaCollection) -> str | None:
    """Why OvertureDB would refuse the chosen theme, as far as its length is known."""
    theme = read_asset(owner, ServerAsset.THEME)
    if theme.youtube_id is None or theme.youtube_duration is None:
        return None
    return theme_length_problem(theme.youtube_duration)


def _theme(owner: MediaItem | MediaCollection) -> str | None:
    """The chosen theme, unless OvertureDB would refuse it."""
    if _theme_problem(owner):
        return None
    return read_asset(owner, ServerAsset.THEME).youtube_id


def item_entry(item: MediaItem) -> dict[str, Any] | None:
    """Return a library item's selections as a catalog entry, if it has any."""
    poster = _catalog_art_url(read_asset(item, ServerAsset.POSTER).url)
    background = _catalog_art_url(read_asset(item, ServerAsset.BACKGROUND).url)
    seasons = [
        {"season_num": season.season_num, "poster_url": url}
        for season in sorted(item.seasons, key=lambda season: season.season_num)
        if (url := _catalog_art_url(read_asset(season, ServerAsset.SEASON_POSTER).url))
    ]
    theme = _theme(item)
    if not (poster or background or theme or seasons):
        return None
    return {
        "media_type": item.media_type.value,
        "title": item.title,
        "year": item.year,
        "tmdb_id": item.tmdb_id,
        "tvdb_id": item.tvdb_id,
        "imdb_id": item.imdb_id,
        "poster_url": poster,
        "background_url": background,
        **({"seasons": seasons} if item.media_type == MediaType.SHOW else {}),
        "youtube_id_overturedb": theme,
        "youtube_id_themerrdb": None,
    }


def collection_entry(
    collection: MediaCollection, catalog: CatalogCollection | None
) -> dict[str, Any] | None:
    """Return a matched collection's art and theme as a catalog entry, if any.

    Its poster goes in the field of the style it was selected as. A ThemerrDB
    theme is not OvertureDB's to take, so it is left out.
    """
    if collection.tmdb_collection_id is None:
        return None
    slot = read_asset(collection, ServerAsset.POSTER)
    poster = _catalog_art_url(slot.url)
    if _consistent_problem(poster, slot.poster_style):
        poster = None
    background = _catalog_art_url(read_asset(collection, ServerAsset.BACKGROUND).url)
    theme = _theme(collection)
    found_by = read_asset(collection, ServerAsset.THEME).theme_found_by
    if found_by is ThemeRunSource.THEMERRDB or (
        catalog and theme == catalog.youtube_id_themerrdb
    ):
        theme = None
    if not (poster or background or theme):
        return None
    chosen = slot.poster_style and collection_poster_field(slot.poster_style)
    return {
        "media_type": CatalogMediaType.COLLECTION.value,
        "title": catalog.title if catalog else collection.title,
        "tmdb_id": collection.tmdb_collection_id,
        **{
            field: poster if field == chosen else None
            for field in COLLECTION_POSTER_FIELDS
        },
        "background_url": background,
        "youtube_id_overturedb": theme,
        "youtube_id_themerrdb": None,
    }


def _stage_batch(
    directory: Path,
    entries: list[dict[str, Any]],
    *,
    drafts: bool = False,
    covered_identities: list[tuple[str, str, str]] | None = None,
) -> list[str]:
    """Stage valid entries; a draft takes precedence over library selections.

    Returns:
        A summary line for each entry the contract refuses.

    Raises:
        InvalidRequestError: When two staged entries claim one identity.
    """
    refused: list[str] = []
    with scratch_database(directory / "export.sqlite") as connection:
        for entry in entries:
            try:
                validate_entry(entry)
            except ValueError as exc:
                refused.append(f"{entry['title']}: {exc}")
                continue
            keys = [
                (media, field, str(value))
                for media, field, value in entry_identities(entry)
            ]
            if not drafts and any(
                connection.execute(
                    "SELECT 1 FROM identities WHERE media = ? AND provider = ? "
                    "AND value = ? AND drafted",
                    key,
                ).fetchone()
                for key in keys
            ):
                continue
            path = entry_repo_path(entry)
            content = json.dumps(entry, ensure_ascii=False, indent=2) + "\n"
            previous = connection.execute(
                "SELECT content FROM files WHERE path = ?", (path,)
            ).fetchone()
            if previous is not None and previous[0] == content:
                continue
            try:
                connection.executemany(
                    "INSERT INTO identities VALUES (?, ?, ?, ?)",
                    [(*key, drafts) for key in keys],
                )
                connection.execute("INSERT INTO files VALUES (?, ?)", (path, content))
            except sqlite3.IntegrityError as exc:
                raise InvalidRequestError(
                    "Resolve conflicting library selections before exporting"
                ) from exc
        if covered_identities:
            connection.executemany(
                "INSERT OR IGNORE INTO identities VALUES (?, ?, ?, 1)",
                covered_identities,
            )
        connection.commit()
    return refused


#: The export summary in the archive; the bulk import reads only its JSON files.
REPORT_NAME = "EXPORT-REPORT.txt"


def _archive(directory: Path, left_out: list[str]) -> Path:
    target = directory / "overturedb-selections.zip"
    with (
        scratch_database(directory / "export.sqlite") as connection,
        ZipFile(target, "w", compression=ZIP_DEFLATED) as archive,
    ):
        for path, content in connection.execute(
            "SELECT path, content FROM files ORDER BY path"
        ):
            archive.writestr(path, content)
        if left_out:
            archive.writestr(
                REPORT_NAME,
                "Left out of this export:\n"
                + "".join(f"- {line}\n" for line in left_out),
            )
    return target


def _consistent_problem(
    poster: str | None, style: CollectionPosterStyle | None
) -> str | None:
    """Why a collection's poster cannot be the consistent poster of *style*."""
    if style in {None, CollectionPosterStyle.INDIVIDUAL} or poster is None:
        return None
    return consistent_poster_problem(poster)


def collection_refusals(collection: MediaCollection) -> list[str]:
    """What OvertureDB would refuse of a collection's art and theme."""
    lines = refusals(collection.title, collection)
    slot = read_asset(collection, ServerAsset.POSTER)
    if problem := _consistent_problem(_catalog_art_url(slot.url), slot.poster_style):
        lines.append(f"{collection.title}: Poster: {problem}")
    return lines


def refusals(title: str, owner: MediaItem | MediaCollection) -> list[str]:
    """The selected art and theme OvertureDB would refuse, as summary lines."""
    lines = art_refusals(
        read_asset(owner, ServerAsset.POSTER).url,
        read_asset(owner, ServerAsset.BACKGROUND).url,
    )
    if problem := _theme_problem(owner):
        lines.append(f"Theme: {problem}")
    return [f"{title}: {line}" for line in lines]


async def export_selections(database: Database, directory: Path) -> Path:
    """Page detached selections; never keep a session during archive I/O.

    Drafts made in the catalog view go first, then library selections, then
    the themes chosen for matched collections.
    """
    await owned_thread(_initialize, directory)
    left_out: list[str] = []
    async with database.read_session() as session:
        drafts = await CatalogDraftRepository(session).list_all()
    # A draft the contract refuses is reported, and leaves its title to the
    # library's selections.
    valid: list[CatalogDraft] = []
    for draft in drafts:
        try:
            validate_entry(draft.entry)
        except ValueError as exc:
            left_out.append(f"Draft of {draft.entry.get('title', 'a title')}: {exc}")
        else:
            valid.append(draft)
    drafts = valid
    await owned_thread(
        _stage_batch,
        directory,
        [draft.entry for draft in drafts],
        drafts=True,
        covered_identities=[
            (draft.media_type.value, name, str(value))
            for draft in drafts
            for name in ("tmdb_id", "tvdb_id", "imdb_id")
            if (value := getattr(draft, name)) is not None
        ],
    )
    after = 0
    while True:
        async with database.read_session() as session:
            items = list(
                (
                    await session.exec(
                        select(MediaItem)
                        .where(
                            col(MediaItem.server_removed_at).is_(None),
                            col(MediaItem.id) > after,
                        )
                        .options(
                            selectinload(
                                cast(
                                    "QueryableAttribute[list[Asset]]",
                                    MediaItem.assets,
                                )
                            ).raiseload(
                                cast(
                                    "QueryableAttribute[list[AssetDelivery]]",
                                    Asset.deliveries,
                                )
                            ),
                            selectinload(
                                cast(
                                    "QueryableAttribute[list[Season]]",
                                    MediaItem.seasons,
                                )
                            )
                            .selectinload(
                                cast(
                                    "QueryableAttribute[list[Asset]]",
                                    Season.assets,
                                )
                            )
                            .raiseload(
                                cast(
                                    "QueryableAttribute[list[AssetDelivery]]",
                                    Asset.deliveries,
                                )
                            ),
                        )
                        .order_by(col(MediaItem.id))
                        .limit(PAGE_SIZE)
                    )
                ).all()
            )
        if not items:
            break
        entries = [entry for item in items if (entry := item_entry(item))]
        left_out.extend(line for item in items for line in refusals(item.title, item))
        left_out.extend(await owned_thread(_stage_batch, directory, entries))
        after = items[-1].id or after
    async with database.read_session() as session:
        collections = await CollectionRepository(session).list_listed()
        catalog = await CatalogRepository(session).collections_by_tmdb_id(
            {row.tmdb_collection_id for row in collections if row.tmdb_collection_id}
        )
    entries = [
        entry
        for row in collections
        if (entry := collection_entry(row, catalog.get(row.tmdb_collection_id or 0)))
    ]
    left_out.extend(
        line
        for row in collections
        if row.tmdb_collection_id is not None
        for line in collection_refusals(row)
    )
    left_out.extend(await owned_thread(_stage_batch, directory, entries))
    return await owned_thread(_archive, directory, left_out)


class _ArchiveResponse(FileResponse):
    """An export archive, whose operation directory goes once it is sent."""

    def __init__(self, path: Path, directory: TemporaryDirectory[str]) -> None:
        super().__init__(path, media_type="application/zip", filename=path.name)
        self.directory = directory

    @override
    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            await owned_thread(self.directory.cleanup)


async def export_archive(database: Database, config_dir: Path) -> FileResponse:
    """Export saved selections as a zip archive, without holding it in memory."""
    directory = OperationDirectory(config_dir)
    try:
        path = await export_selections(database, Path(directory.name))
        return _ArchiveResponse(path, directory)
    except BaseException:
        await owned_thread(directory.cleanup)
        raise
