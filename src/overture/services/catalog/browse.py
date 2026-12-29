"""The OvertureDB catalog as the catalog view browses and edits it."""

lazy from collections import Counter
lazy from datetime import datetime
lazy from typing import Any

lazy from sqlmodel import col, func, select
lazy from sqlmodel.ext.asyncio.session import AsyncSession

lazy from overture.catalog_contract.contract import (
    ART_FIELDS,
    IDENTITY_FIELDS,
    OPTIONAL_ENTRY_FIELDS,
    SeasonEntry,
    catalog_art_url,
    entry_fields,
    entry_file_stem,
    parse_entry_file_stem,
    validate_entry,
)
lazy from overture.db.models.catalog import CatalogDraft, StoredEntry
lazy from overture.db.models.media_collection import MediaCollection
lazy from overture.db.session import Database
lazy from overture.domain import (
    ArtType,
    CatalogMediaType,
    CollectionPosterStyle,
    MediaType,
)
lazy from overture.repositories.catalog import (
    CatalogRepository,
    external_ids,
    same_title,
)
lazy from overture.repositories.catalog_drafts import CatalogDraftRepository
lazy from overture.repositories.media_items import MediaItemRepository
lazy from overture.schemas.catalog import (
    CatalogCounts,
    CatalogDraftsDiscard,
    CatalogDraftsDiscarded,
    CatalogDraftUpdate,
    CatalogEntry,
    CatalogEntryDetail,
    CatalogEntryRow,
)
lazy from overture.services.catalog.entries import (
    COLLECTION_POSTER_FIELD,
    Entry,
)
lazy from overture.services.catalog.issue import contribution_issue
lazy from overture.services.schedules.store import catalog_enabled
lazy from overture.utils.art_urls import art_preview_url
lazy from overture.utils.errors import (
    ConflictError,
    InvalidRequestError,
    NotFoundError,
)
lazy from overture.utils.time import utc_now


def _draft_entries(
    drafts: list[CatalogDraft], media_type: CatalogMediaType
) -> dict[tuple[str, int | str], Entry]:
    return {
        (field, value): draft.entry
        for draft in drafts
        if draft.media_type is media_type
        for field in IDENTITY_FIELDS
        if (value := getattr(draft, field)) is not None
    }


#: What the library holds for an identity: its ID and every ID it carries.
type _Link = tuple[int, dict[str, int | str]]


def _proposed(entry: Entry, changes: dict[str, Any]) -> Entry:
    """Return *entry* with *changes*, every artwork link in the catalog's form.

    ``no_theme`` is kept only while set, and a theme of OvertureDB's clears it.

    Raises:
        InvalidRequestError: When a link is not catalog artwork or the changed
            entry breaks the contract.
    """
    fields: dict[str, Any] = {**entry, **changes}
    if fields.get("youtube_id_overturedb") or not fields.get("no_theme"):
        fields.pop("no_theme", None)
    try:
        for name in ART_FIELDS:
            if url := fields.get(name):
                fields[name] = catalog_art_url(url)
        seasons: list[SeasonEntry] | None = fields.get("seasons")
        if seasons:
            fields["seasons"] = [
                {**season, "poster_url": catalog_art_url(season["poster_url"])}
                for season in seasons
            ]
        return validate_entry(fields)
    except ValueError as exc:
        raise InvalidRequestError(str(exc)) from exc


class CatalogBrowser:
    """List, read and draft changes to the whole catalog."""

    def __init__(self, *, database: Database) -> None:
        self._database = database

    async def counts(self) -> CatalogCounts:
        """Count the catalog's entries of each kind, and every draft."""
        async with self._database.read_session() as session:
            await _require_enabled(session)
            counted = await session.exec(
                select(StoredEntry.media_type, func.count()).group_by(
                    col(StoredEntry.media_type)
                )
            )
            entries = Counter(dict(counted.all()))
            drafts = await session.exec(select(func.count()).select_from(CatalogDraft))
            return CatalogCounts(
                movies=entries[CatalogMediaType.MOVIE],
                shows=entries[CatalogMediaType.SHOW],
                collections=entries[CatalogMediaType.COLLECTION],
                drafts=drafts.one(),
            )

    async def list_entries(
        self,
        media_type: CatalogMediaType,
        *,
        posters: CollectionPosterStyle = CollectionPosterStyle.INDIVIDUAL,
    ) -> list[CatalogEntryRow]:
        """Return every catalog entry of a media type with its library links.

        A collection's row shows its poster of the *posters* style.
        """
        async with self._database.read_session() as session:
            await _require_enabled(session)
            catalog = CatalogRepository(session)
            entries = await catalog.list_entries(media_type)
            drafts = await CatalogDraftRepository(session).list_all()
            links = await self._library_links(session, media_type)
            local = await catalog.local_art(
                collections=media_type is CatalogMediaType.COLLECTION,
                owner_ids={owner for owner, _ in links.values()},
            )
        drafted = _draft_entries(drafts, media_type)
        return sorted(
            (self._row(entry, links, drafted, posters, local) for entry in entries),
            key=lambda row: (row.title.casefold(), row.year or 0, row.entry_key),
        )

    async def movie_artwork(self, tmdb_ids: set[int]) -> dict[int, CatalogEntryRow]:
        """Return catalog movie rows with draft overrides for collection members."""
        async with self._database.read_session() as session:
            await _require_enabled(session)
            entries = await CatalogRepository(session).by_tmdb_id(
                CatalogMediaType.MOVIE, tmdb_ids
            )
            drafts = await CatalogDraftRepository(session).list_all()
        drafted = _draft_entries(drafts, CatalogMediaType.MOVIE)
        return {
            tmdb_id: self._row(entry, {}, drafted, CollectionPosterStyle.INDIVIDUAL, {})
            for tmdb_id, entry in entries.items()
        }

    @staticmethod
    def _row(
        entry: Entry,
        links: dict[tuple[str, int | str], _Link],
        drafted: dict[tuple[str, int | str], Entry],
        posters: CollectionPosterStyle,
        local: dict[int, dict[str, str]],
    ) -> CatalogEntryRow:
        ours = external_ids(entry)
        identities = ours.items()
        link = next(
            (
                links[key][0]
                for key in identities
                if key in links and same_title(links[key][1], ours)
            ),
            None,
        )
        effective = next((drafted[key] for key in identities if key in drafted), entry)
        poster = effective.get(
            COLLECTION_POSTER_FIELD[posters]
            if entry["media_type"] == "collection"
            else "poster_url"
        )
        return CatalogEntryRow(
            entry_key=entry_file_stem(entry),
            media_type=CatalogMediaType(effective["media_type"]),
            title=effective["title"],
            year=effective.get("year"),
            tmdb_id=effective["tmdb_id"],
            tvdb_id=effective.get("tvdb_id"),
            imdb_id=effective.get("imdb_id"),
            poster_url=poster,
            poster_preview_url=art_preview_url(poster, ArtType.POSTER)
            if poster
            else None,
            background_url=effective["background_url"],
            season_posters=len(effective.get("seasons", [])),
            youtube_id_overturedb=effective["youtube_id_overturedb"],
            youtube_id_themerrdb=effective["youtube_id_themerrdb"],
            no_theme=effective.get("no_theme", False),
            has_draft=any(key in drafted for key in identities),
            library_item_id=link if entry["media_type"] != "collection" else None,
            library_collection_id=link if entry["media_type"] == "collection" else None,
            local_art=local.get(link, {}) if link is not None else {},
        )

    @staticmethod
    async def _library_links(
        session: AsyncSession, media_type: CatalogMediaType, entry: Entry | None = None
    ) -> dict[tuple[str, int | str], _Link]:
        """Return what the library holds for each identity: an item or collection."""
        if media_type is not CatalogMediaType.COLLECTION:
            return await MediaItemRepository(session).visible_ids_by_identity(
                MediaType(media_type), external_ids(entry).items() if entry else None
            )
        stmt = select(MediaCollection)
        if entry is not None:
            stmt = stmt.where(
                col(MediaCollection.tmdb_collection_id) == entry["tmdb_id"]
            )
        return {
            ("tmdb_id", row.tmdb_collection_id): (
                row.id,
                {"tmdb_id": row.tmdb_collection_id},
            )
            for row in await session.exec(stmt)
            if row.tmdb_collection_id is not None and row.id is not None
        }

    async def _detail(
        self, session: AsyncSession, media_type: CatalogMediaType, entry: Entry
    ) -> CatalogEntryDetail:
        draft = await CatalogDraftRepository(session).find(
            media_type, external_ids(entry).items()
        )
        links = await self._library_links(session, media_type, entry)
        local = await CatalogRepository(session).local_art(
            collections=media_type is CatalogMediaType.COLLECTION,
            owner_ids={owner for owner, _ in links.values()},
        )
        row = self._row(entry, links, {}, CollectionPosterStyle.INDIVIDUAL, local)
        return CatalogEntryDetail(
            entry_key=row.entry_key,
            entry=CatalogEntry.model_validate(entry),
            draft=CatalogEntry.model_validate(draft.entry) if draft else None,
            draft_issue=contribution_issue(draft.entry, [], current=entry)
            if draft
            else None,
            library_item_id=row.library_item_id,
            library_collection_id=row.library_collection_id,
            local_art=row.local_art,
        )

    async def get_entry(
        self, media_type: CatalogMediaType, entry_key: str
    ) -> CatalogEntryDetail:
        """Return one catalog entry with its draft and library links."""
        async with self._database.read_session() as session:
            entry = await _entry(session, media_type, entry_key)
            return await self._detail(session, media_type, entry)

    async def save_draft(
        self, media_type: CatalogMediaType, entry_key: str, body: CatalogDraftUpdate
    ) -> CatalogEntryDetail:
        """Apply changes to an entry's draft; a draft equal to the entry goes away.

        Raises:
            OvertureError: When the changed entry breaks the contract.
        """
        changes = body.model_dump(exclude_unset=True)
        fields = {*entry_fields(media_type), *OPTIONAL_ENTRY_FIELDS[media_type]}
        if changes.get("no_theme"):
            changes["youtube_id_overturedb"] = None
        if unknown := sorted(set(changes) - fields):
            raise InvalidRequestError(
                f"A {media_type} entry has no {', '.join(unknown)}"
            )
        async with self._database.write_session() as session:
            entry = await _entry(session, media_type, entry_key)
            repository = CatalogDraftRepository(session)
            draft = await repository.find(media_type, external_ids(entry).items())
            proposed = _proposed(draft.entry if draft else entry, changes)
            conflicting = await repository.find(
                media_type, external_ids(proposed).items()
            )
            if conflicting is not None and (
                draft is None or conflicting.id != draft.id
            ):
                raise ConflictError("Another draft already uses this identity")
            if proposed == entry:
                if draft is not None:
                    await session.delete(draft)
            else:
                draft = draft or CatalogDraft(
                    media_type=media_type, entry=proposed, updated_at=utc_now()
                )
                draft.sqlmodel_update(
                    {
                        "entry": proposed,
                        # Lookup identities belong to the original entry, even
                        # when the contribution corrects an identifier.
                        **{field: entry.get(field) for field in IDENTITY_FIELDS},
                        "updated_at": utc_now(),
                    }
                )
                session.add(draft)
            await session.flush()
            return await self._detail(session, media_type, entry)

    async def discard_draft(
        self, media_type: CatalogMediaType, entry_key: str
    ) -> CatalogEntryDetail:
        """Remove an entry's draft."""
        async with self._database.write_session() as session:
            entry = await _entry(session, media_type, entry_key)
            draft = await CatalogDraftRepository(session).find(
                media_type, external_ids(entry).items()
            )
            if draft is not None:
                await session.delete(draft)
                await session.flush()
            return await self._detail(session, media_type, entry)

    async def discard_drafts(
        self, media_type: CatalogMediaType, body: CatalogDraftsDiscard
    ) -> CatalogDraftsDiscarded:
        """Remove the drafts of the named entries; names without one are skipped."""
        discarded = 0
        async with self._database.write_session() as session:
            drafts = CatalogDraftRepository(session)
            for entry_key in dict.fromkeys(body.entry_keys):
                try:
                    entry = await _entry(session, media_type, entry_key)
                except NotFoundError:
                    continue
                draft = await drafts.find(media_type, external_ids(entry).items())
                if draft is not None and _discardable(draft, body.exported_at):
                    await session.delete(draft)
                    discarded += 1
        return CatalogDraftsDiscarded(discarded=discarded)


def _discardable(draft: CatalogDraft, exported_at: datetime | None) -> bool:
    """Whether a draft may go: any, or only one an export at *exported_at* carried.

    The export leaves out a draft the contract refuses, and a draft changed
    after it started holds what the export did not.
    """
    if exported_at is None:
        return True
    if draft.updated_at > exported_at:
        return False
    try:
        validate_entry(draft.entry)
    except ValueError:
        return False
    return True


async def _entry(
    session: AsyncSession, media_type: CatalogMediaType, entry_key: str
) -> Entry:
    """Return the catalog entry an entry name identifies.

    Raises:
        NotFoundError: When the name is malformed or nothing matches.
    """
    await _require_enabled(session)
    try:
        field, value = parse_entry_file_stem(entry_key)
    except ValueError as exc:
        raise NotFoundError("Catalog entry not found") from exc
    entry = await CatalogRepository(session).find(media_type, field, value)
    if entry is None:
        raise NotFoundError("Catalog entry not found")
    return entry


async def _require_enabled(session: AsyncSession) -> None:
    if not await catalog_enabled(session):
        raise ConflictError("OvertureDB is disabled")
