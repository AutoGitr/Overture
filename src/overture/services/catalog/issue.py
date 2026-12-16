"""Prefilled OvertureDB issues that contribute one entry each."""

lazy from typing import Any, cast
lazy from urllib.parse import urlencode

lazy from sqlalchemy.orm import QueryableAttribute, selectinload
lazy from sqlmodel import col, select

lazy from overture.catalog_contract.contract import (
    ISSUE_FORM_FIELDS,
    ISSUE_FORMS,
    PRESET_ISSUE_FORM,
    PRESET_ISSUE_FORM_FIELDS,
    validate_entry,
)
lazy from overture.db.models.media_collection import MediaCollection
lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.models.season import Season
lazy from overture.db.session import Database
lazy from overture.db.stored import stored_id
lazy from overture.repositories.catalog import CatalogRepository
lazy from overture.schemas.catalog import ContributionIssue
lazy from overture.schemas.collection_presets import PresetExport
lazy from overture.services.catalog.entries import (
    catalog_collection_entry,
    catalog_item_entry,
)
lazy from overture.services.catalog.export import (
    collection_entry,
    collection_refusals,
    item_entry,
    refusals,
)
lazy from overture.services.catalog.lookup import find_public_item
lazy from overture.services.catalog.remote import OVERTUREDB_REPO_URL
lazy from overture.utils.errors import NotFoundError

#: The longest issue link GitHub opens; a longer one is refused outright.
MAX_ISSUE_URL_LENGTH = 8000
#: The kind each issue form's title starts with, as its template writes it.
_TITLE_KINDS = frozendict(
    {
        "movie": "Movie",
        "show": "Show",
        "collection": "Collection",
    }
)
#: How the reason for a modification names each field the issue replaces.
_REPLACED = frozendict(
    {
        "title": "title",
        "year": "year",
        "tmdb_id": "TMDB ID",
        "tvdb_id": "TVDB ID",
        "imdb_id": "IMDb ID",
        "poster_url": "poster",
        "poster_url_individual": "individual poster",
        "poster_url_matte": "matte poster",
        "poster_url_overlay": "overlay poster",
        "background_url": "background",
        "seasons": "seasons",
        "youtube_id_overturedb": "theme",
    }
)


def _value(field: str, value: Any) -> str | None:
    if value is None or value is False:
        return None
    if field == "seasons":
        return (
            "\n".join(
                f"{season['season_num']}={season['poster_url']}" for season in value
            )
            or None
        )
    return str(value)


def _season_posters(entry: dict[str, Any]) -> dict[int, str]:
    seasons: list[dict[str, Any]] = entry.get("seasons") or []
    return {int(season["season_num"]): str(season["poster_url"]) for season in seasons}


def _replacement(
    field: str, label: str, entry: dict[str, Any], current: dict[str, Any]
) -> str | None:
    """How the reason names *field* when *entry* replaces what *current* holds."""
    if field == "seasons":
        held = _season_posters(current)
        numbers = [
            str(number)
            for number, url in _season_posters(entry).items()
            if held.get(number) not in {None, url}
        ]
        return f"season {', '.join(numbers)} posters" if numbers else None
    old, new = current.get(field), entry.get(field)
    return label if None not in {old, new} and old != new else None


def _replaced(entry: dict[str, Any], current: dict[str, Any]) -> list[str]:
    """What *entry* changes that OvertureDB already holds, in form order."""
    return [
        text
        for field, label in _REPLACED.items()
        if (text := _replacement(field, label, entry, current))
    ]


def contribution_issue(
    entry: dict[str, Any] | None,
    left_out: list[str],
    *,
    current: dict[str, Any] | None = None,
) -> ContributionIssue:
    """Return the issue that contributes *entry*, or why there is none.

    *current* is the entry OvertureDB holds, whose values the notes name as
    replaced. The link fills only fields complete as they stand: GitHub writes
    a link's values back over a form's fields as the contributor edits others,
    so the reason, which only the contributor can give, stays empty. GitHub
    cannot tick an issue form's checkboxes from a link either, so a draft that
    records no theme says so instead.
    """
    if entry is None:
        return ContributionIssue(reason="Nothing is selected to contribute")
    try:
        validate_entry(entry)
    except ValueError as exc:
        return ContributionIssue(reason=str(exc))
    media_type = entry["media_type"]
    title = entry["title"] + (f" ({entry['year']})" if entry.get("year") else "")
    query = {
        "template": ISSUE_FORMS[media_type],
        "title": f"[{_TITLE_KINDS[media_type]}]: {title}",
    }
    for field, form_field in ISSUE_FORM_FIELDS.items():
        if field != "no_theme" and (value := _value(field, entry.get(field))):
            query[form_field] = value
    notes = list(left_out)
    if replaced := _replaced(entry, current or {}):
        notes.append(
            f"Explain under Reason for modification why it replaces the "
            f"{', '.join(replaced)} OvertureDB holds"
        )
    if entry.get("no_theme"):
        notes.append("Tick No theme on the form")
    url = f"{OVERTUREDB_REPO_URL}/issues/new?{urlencode(query)}"
    if len(url) > MAX_ISSUE_URL_LENGTH and query.pop(
        ISSUE_FORM_FIELDS["seasons"], None
    ):
        url = f"{OVERTUREDB_REPO_URL}/issues/new?{urlencode(query)}"
        notes.append(
            "Add the season posters under Season posters, as the exported "
            "catalog file lists them: the link cannot carry so many"
        )
    return ContributionIssue(url=url, notes=notes)


async def item_issue(item_id: int, *, database: Database) -> ContributionIssue:
    """Return the issue contributing a library item's saved selections."""
    async with database.read_session() as session:
        item = (
            await session.exec(
                select(MediaItem)
                .where(col(MediaItem.id) == item_id)
                .options(
                    selectinload(
                        cast("QueryableAttribute[list[Season]]", MediaItem.seasons)
                    )
                )
            )
        ).first()
        if item is None:
            raise NotFoundError("Item not found")
        current = None
        if (public := await find_public_item(session, item)) is not None:
            seasons = await CatalogRepository(session).list_seasons(stored_id(public))
            current = catalog_item_entry(
                public,
                {
                    season.season_num: season.poster_url
                    for season in seasons
                    if season.poster_url
                },
            )
    return contribution_issue(
        item_entry(item), refusals(item.title, item), current=current
    )


async def collection_issue(
    collection_id: int, *, database: Database
) -> ContributionIssue:
    """Return the issue contributing a library collection's art and theme."""
    async with database.read_session() as session:
        row = await session.get(MediaCollection, collection_id)
        if row is None:
            raise NotFoundError("Collection not found")
        if row.tmdb_collection_id is None:
            return ContributionIssue(
                reason="Only collections matched to a TMDB collection are in OvertureDB"
            )
        catalog = await CatalogRepository(session).collections_by_tmdb_id(
            {row.tmdb_collection_id}
        )
    held = catalog.get(row.tmdb_collection_id)
    return contribution_issue(
        collection_entry(row, held),
        collection_refusals(row),
        current=catalog_collection_entry(held) if held else None,
    )


def preset_issue(
    exported: PresetExport, *, title: str, source: str | None
) -> ContributionIssue:
    """Return the issue that contributes *exported* as a preset, or why there is none.

    The link fills the title and, while it stays short enough for GitHub to
    open, the file itself. *source* is the ID of the published preset the
    collection or set was saved from, which a change to that preset names.
    The description and category are the contributor's to write.
    """
    if exported.text is None:
        return ContributionIssue(
            reason="; ".join(
                f"{refusal.title}: {refusal.reason}" for refusal in exported.refused
            )
            or "Nothing chosen can be exported"
        )
    query = {
        "template": PRESET_ISSUE_FORM,
        "title": f"[Preset]: {title}",
        PRESET_ISSUE_FORM_FIELDS["title"]: title,
        PRESET_ISSUE_FORM_FIELDS["file"]: exported.text,
    }
    notes = [
        *(
            f"Leaves out {refusal.title}: {refusal.reason}"
            for refusal in exported.refused
        ),
        *exported.warnings,
    ]
    url = f"{OVERTUREDB_REPO_URL}/issues/new?{urlencode(query)}"
    if len(url) > MAX_ISSUE_URL_LENGTH:
        del query[PRESET_ISSUE_FORM_FIELDS["file"]]
        url = f"{OVERTUREDB_REPO_URL}/issues/new?{urlencode(query)}"
        notes.append("Attach the exported file under Preset file")
    notes.append("Describe the preset and choose its category")
    if source is not None:
        notes.append(
            f"To change OvertureDB's {source} preset it was saved from, give "
            f"{source} as the Preset ID and explain why under Reason for modification"
        )
    return ContributionIssue(url=url, notes=notes)
