"""TMDB search, and items that exist only once their first asset is chosen.

A TMDB result opens like a library item before anything is stored. Its first
art or theme selection creates the media item - with its seasons, for a show -
and records the selection in one transaction, so a refused selection leaves no
row behind. The item has no local folder, so it records selections only.
"""

lazy import asyncio
lazy import logging
lazy from collections.abc import AsyncGenerator, Mapping
lazy from contextlib import asynccontextmanager, nullcontext

lazy from sqlmodel.ext.asyncio.session import AsyncSession

lazy from overture.config import Settings
lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.models.season import Season
lazy from overture.db.models.settings import get_app_settings
lazy from overture.db.session import Database
lazy from overture.db.stored import stored_id
lazy from overture.domain import (
    ArtSource,
    ArtType,
    CatalogMediaType,
    MediaType,
    TmdbSearchBy,
)
lazy from overture.integrations.tmdb import (
    TMDBClient,
    TmdbCollection,
    TmdbDetails,
    TmdbPerson,
    TmdbTitle,
)
lazy from overture.repositories.media_items import MediaItemRepository
lazy from overture.repositories.seasons import SeasonRepository
lazy from overture.schemas.art import ArtSourcesResponse, SaveArtRequest
lazy from overture.schemas.catalog import CatalogSources
lazy from overture.schemas.common import SaveSelectionResponse
lazy from overture.schemas.library import ItemSelectionResponse, LibraryChangeSource
lazy from overture.schemas.themes import SelectThemeRequest
lazy from overture.schemas.tmdb import (
    CollectionArtworkSource,
    TmdbCollectionResponse,
    TmdbCollectionResult,
    TmdbItemPreview,
    TmdbItemResult,
    TmdbPersonResult,
    TmdbPersonSearchResponse,
    TmdbSearchResponse,
    TmdbSearchResult,
    TmdbSeasonPreview,
)
lazy from overture.services.art.candidates import CandidatePolicy
lazy from overture.services.art.service import ArtService
lazy from overture.services.catalog.browse import CatalogBrowser
lazy from overture.services.catalog.lookup import sources_for
lazy from overture.services.downloads.queue import DownloadQueue, QueuedJob
lazy from overture.services.items.library import emit_library_item_upserted
lazy from overture.services.needs import apply_needs
lazy from overture.services.themes import ThemesService
lazy from overture.utils.art_urls import art_preview_url
lazy from overture.utils.errors import (
    ConflictError,
    InvalidRequestError,
    NotFoundError,
)
lazy from overture.utils.locks import KeyedLock
lazy from overture.utils.tmdb_links import tmdb_page_id
lazy from overture.ws.events import EventPublisher

logger = logging.getLogger(__name__)


def unsaved_item(details: TmdbDetails) -> MediaItem:
    """Return the media item a TMDB movie or show becomes, not yet stored."""
    return MediaItem(
        media_type=details.media_type,
        title=details.title,
        year=details.year,
        tmdb_id=details.tmdb_id,
        tvdb_id=details.tvdb_id,
        imdb_id=details.imdb_id,
    )


def _guids(details: TmdbDetails) -> dict[str, str]:
    """Return the external IDs that sync also matches stored items by."""
    guids = {"tmdb": str(details.tmdb_id)}
    if details.tvdb_id is not None:
        guids["tvdb"] = str(details.tvdb_id)
    if details.imdb_id is not None:
        guids["imdb"] = details.imdb_id
    return guids


def _season_num(
    details: TmdbDetails, art_type: ArtType, season_num: int | None
) -> int | None:
    """Return the slot's season number, refusing one the show does not have.

    Raises:
        InvalidRequestError: When a season poster names no season of the show.
    """
    if not art_type.owned_by_season:
        return None
    if season_num not in {season.season_num for season in details.tracked_seasons}:
        raise InvalidRequestError(
            f"{art_type.value} needs a season_num naming a season of this show"
        )
    return season_num


def _preview(url: str | None, art_type: ArtType) -> str | None:
    return url and art_preview_url(url, art_type)


def tmdb_item_result(
    media_type: MediaType, title: TmdbTitle, existing_item_id: int | None
) -> TmdbItemResult:
    """Map a TMDB movie or show to its search result."""
    return TmdbItemResult(
        media_type=media_type,
        tmdb_id=title.tmdb_id,
        title=title.title,
        year=title.year,
        poster_url=title.poster_url,
        poster_preview_url=_preview(title.poster_url, ArtType.POSTER),
        existing_item_id=existing_item_id,
    )


def tmdb_collection_result(title: TmdbTitle) -> TmdbCollectionResult:
    """Map a TMDB collection to its search result."""
    return TmdbCollectionResult(
        tmdb_id=title.tmdb_id,
        title=title.title,
        poster_url=title.poster_url,
        poster_preview_url=_preview(title.poster_url, ArtType.POSTER),
    )


def tmdb_person_result(person: TmdbPerson) -> TmdbPersonResult:
    """Map a TMDB person to its search result."""
    return TmdbPersonResult(
        tmdb_id=person.tmdb_id,
        name=person.name,
        known_for_department=person.known_for_department,
        profile_url=person.profile_url,
        profile_preview_url=_preview(person.profile_url, ArtType.POSTER),
    )


def tmdb_collection_response(
    collection: TmdbCollection, existing_item_ids: Mapping[int, int]
) -> TmdbCollectionResponse:
    """Map a collection to its response, oldest movie first."""
    return TmdbCollectionResponse(
        tmdb_id=collection.tmdb_id,
        title=collection.title,
        items=[
            tmdb_item_result(MediaType.MOVIE, part, existing_item_ids.get(part.tmdb_id))
            for part in collection.parts
        ],
    )


def tmdb_item_preview(
    details: TmdbDetails, existing_item_id: int | None
) -> TmdbItemPreview:
    """Map TMDB details to the unsaved item's preview."""
    return TmdbItemPreview(
        media_type=details.media_type,
        tmdb_id=details.tmdb_id,
        title=details.title,
        year=details.year,
        tvdb_id=details.tvdb_id,
        imdb_id=details.imdb_id,
        poster_url=details.poster_url,
        poster_preview_url=_preview(details.poster_url, ArtType.POSTER),
        background_url=details.background_url,
        seasons=[
            TmdbSeasonPreview(
                season_num=season.season_num,
                title=season.title,
                poster_url=season.poster_url,
                poster_preview_url=_preview(season.poster_url, ArtType.SEASON_POSTER),
            )
            for season in details.tracked_seasons
        ],
        existing_item_id=existing_item_id,
    )


class TmdbItemsService:
    """Search TMDB and record the first selections of its movies and shows."""

    def __init__(
        self,
        *,
        app_config: Settings,
        database: Database,
        tmdb_client: TMDBClient,
        art: ArtService,
        themes: ThemesService,
        downloads: DownloadQueue,
        asset_locks: KeyedLock[int | str],
        publisher: EventPublisher,
        catalog: CatalogBrowser,
    ) -> None:
        self._config = app_config
        self._database = database
        self._tmdb = tmdb_client
        self._art = art
        self._themes = themes
        self._downloads = downloads
        self._asset_locks = asset_locks
        self._publisher = publisher
        self._catalog = catalog

    def _require_configured(self) -> None:
        """Refuse every TMDB request while no API key is set.

        Raises:
            ConflictError: When TMDB is not configured.
        """
        if not self._config.tmdb_configured:
            raise ConflictError("Set TMDB_READ_ACCESS_TOKEN to use TMDB")

    async def _details(self, media_type: MediaType, tmdb_id: int) -> TmdbDetails:
        """Return a movie or show from TMDB.

        Raises:
            NotFoundError: When TMDB is unset, fails, or has no such title.
        """
        self._require_configured()
        details = await self._tmdb.get_details(media_type, tmdb_id)
        if details is None:
            raise NotFoundError(f"TMDB has no {media_type.value} {tmdb_id}.")
        return details

    async def _titles_of(
        self, media_type: MediaType, query: str, by: TmdbSearchBy
    ) -> tuple[str | None, tuple[TmdbTitle, ...]]:
        """The first match of a person, company, keyword or list, and its titles."""
        tmdb_id = tmdb_page_id(query)
        match by:
            case TmdbSearchBy.PERSON:
                person = (
                    await self._tmdb.get_person(tmdb_id)
                    if tmdb_id
                    else next(iter(await self._tmdb.search_people(query)), None)
                )
                if person is None:
                    return None, ()
                return person.name, await self._tmdb.person_titles(
                    person.tmdb_id, media_type
                )
            case TmdbSearchBy.COMPANY | TmdbSearchBy.KEYWORD:
                named = (
                    await self._tmdb.get_named(by, tmdb_id)
                    if tmdb_id
                    else next(iter(await self._tmdb.search_named(by, query)), None)
                )
                if named is None:
                    return None, ()
                return named.name, await self._tmdb.discover(
                    media_type, by, named.tmdb_id
                )
            case TmdbSearchBy.LIST:
                if tmdb_id is None:
                    return None, ()
                return await self._tmdb.get_list_name(tmdb_id), (
                    await self._tmdb.list_titles(tmdb_id, media_type)
                )
            case TmdbSearchBy.TITLE:
                return None, ()

    async def _title_search(
        self, media_type: MediaType, query: str
    ) -> tuple[tuple[TmdbTitle, ...], tuple[TmdbTitle, ...]]:
        """Return the titles, and for movies the collections, matching *query*."""
        if media_type != MediaType.MOVIE:
            return await self._tmdb.search("tv", query), ()
        items, collections = await asyncio.gather(
            self._tmdb.search("movie", query), self._tmdb.search("collection", query)
        )
        return items, collections

    async def _id_lookup(
        self, media_type: MediaType, tmdb_id: int
    ) -> tuple[tuple[TmdbTitle, ...], tuple[TmdbTitle, ...]]:
        """Return the title, and for movies the collection, with this TMDB ID."""
        if media_type == MediaType.MOVIE:
            details, collection = await asyncio.gather(
                self._tmdb.get_details(media_type, tmdb_id),
                self._tmdb.get_collection(tmdb_id),
            )
        else:
            details = await self._tmdb.get_details(media_type, tmdb_id)
            collection = None
        return (
            (details.summary,) if details else (),
            (collection.summary,) if collection else (),
        )

    async def search(
        self,
        media_type: MediaType,
        query: str,
        by: TmdbSearchBy = TmdbSearchBy.TITLE,
    ) -> TmdbSearchResponse:
        """Search TMDB for titles by name, or by who or what they belong to.

        A title search also looks a number up as a TMDB ID: a number can be an
        ID or a title ("1917"), so it is both, the ID's matches first. Movies
        also find collections. A person, company, keyword or list search takes
        a name, a TMDB ID or a TMDB page link, and lists the titles of the
        first match.
        """
        self._require_configured()
        query = query.strip()
        if not query:
            return TmdbSearchResponse(results=[])
        if by is not TmdbSearchBy.TITLE:
            matched, titles = await self._titles_of(media_type, query, by)
            return TmdbSearchResponse(
                results=await self._item_results(media_type, titles), matched=matched
            )
        searches = [self._title_search(media_type, query)]
        if query.isdecimal():
            searches.insert(0, self._id_lookup(media_type, int(query)))
        found = await asyncio.gather(*searches)
        # A title both searches find is listed once, where it first appears.
        items = {
            title.tmdb_id: title for titles, _collections in found for title in titles
        }
        collections = {
            title.tmdb_id: title
            for _titles, collections in found
            for title in collections
        }

        return TmdbSearchResponse(
            results=[
                *await self._item_results(media_type, tuple(items.values())),
                *(
                    tmdb_collection_result(collection)
                    for collection in collections.values()
                ),
            ]
        )

    async def _item_results(
        self, media_type: MediaType, titles: tuple[TmdbTitle, ...]
    ) -> list[TmdbSearchResult]:
        """The titles as results, each naming the library item it is, if any."""
        async with self._database.read_session() as db:
            existing = await MediaItemRepository(db).ids_by_tmdb_ids(
                media_type, {title.tmdb_id for title in titles}
            )
        return [
            tmdb_item_result(media_type, title, existing.get(title.tmdb_id))
            for title in titles
        ]

    async def search_people(self, query: str) -> TmdbPersonSearchResponse:
        """Search TMDB people by name or numeric person ID."""
        self._require_configured()
        query = query.strip()
        if not query:
            return TmdbPersonSearchResponse(results=[])
        if query.isdecimal():
            person, found = await asyncio.gather(
                self._tmdb.get_person(int(query)),
                self._tmdb.search_people(query),
            )
            people = {
                entry.tmdb_id: entry
                for entry in (*((person,) if person else ()), *found)
            }
        else:
            found = await self._tmdb.search_people(query)
            people = {entry.tmdb_id: entry for entry in found}
        return TmdbPersonSearchResponse(
            results=[tmdb_person_result(entry) for entry in people.values()]
        )

    async def collection(
        self,
        collection_id: int,
        *,
        artwork_source: CollectionArtworkSource = ArtSource.TMDB,
    ) -> TmdbCollectionResponse:
        """Return a TMDB collection's movies.

        Raises:
            NotFoundError: When TMDB is unset, fails, or has no such
                collection.
        """
        self._require_configured()
        collection = await self._tmdb.get_collection(collection_id)
        if collection is None:
            raise NotFoundError(f"TMDB has no collection {collection_id}.")
        async with self._database.read_session() as db:
            existing = await MediaItemRepository(db).ids_by_tmdb_ids(
                MediaType.MOVIE, {part.tmdb_id for part in collection.parts}
            )
        response = tmdb_collection_response(collection, existing)
        if artwork_source == ArtSource.OVERTUREDB:
            catalog = await self._catalog.movie_artwork(
                {part.tmdb_id for part in collection.parts}
            )
            for member in response.items:
                entry = catalog.get(member.tmdb_id)
                member.poster_url = entry.poster_url if entry else None
                member.poster_preview_url = entry.poster_preview_url if entry else None
                member.catalog_entry_key = entry.entry_key if entry else None
                if entry:
                    member.title = entry.title
                    member.year = entry.year
        return response

    async def preview(self, media_type: MediaType, tmdb_id: int) -> TmdbItemPreview:
        """Describe a TMDB movie or show, naming the stored item it matches."""
        details = await self._details(media_type, tmdb_id)
        async with self._database.read_session() as db:
            existing = await MediaItemRepository(db).find_by_external_guids(
                _guids(details), media_type
            )
        return tmdb_item_preview(details, existing.id if existing else None)

    async def art_sources(
        self,
        media_type: MediaType | CatalogMediaType,
        tmdb_id: int,
        art_type: ArtType,
        season_num: int | None,
    ) -> ArtSourcesResponse:
        """Return artwork options for an unsaved item or catalog collection.

        Raises:
            InvalidRequestError: When a collection requests a season poster.
        """
        if media_type == CatalogMediaType.COLLECTION:
            self._require_configured()
            if art_type.owned_by_season:
                raise InvalidRequestError("Collections have no season posters.")
            async with self._database.read_session() as session:
                policy = CandidatePolicy.of(await get_app_settings(session))
            candidates = await self._tmdb.art_candidates(
                CatalogMediaType.COLLECTION,
                tmdb_id,
                art_type,
                language_filter=policy.tmdb_language_filter,
            )
            return ArtSourcesResponse(
                sources={
                    "tmdb": [
                        candidate
                        for candidate in candidates
                        if policy.accepts(candidate, art_type)
                    ]
                }
            )
        details = await self._details(MediaType(media_type), tmdb_id)
        return await self._art.sources_for(
            unsaved_item(details), art_type, _season_num(details, art_type, season_num)
        )

    async def catalog_sources(
        self, media_type: MediaType, tmdb_id: int
    ) -> CatalogSources:
        """Return what OvertureDB holds for an unsaved item."""
        details = await self._details(media_type, tmdb_id)
        async with self._database.read_session() as db:
            return await sources_for(db, unsaved_item(details), [])

    @staticmethod
    async def _stored_item(db: AsyncSession, details: TmdbDetails) -> MediaItem:
        """Return the item these IDs name, creating it and its seasons if new."""
        existing = await MediaItemRepository(db).find_by_external_guids(
            _guids(details), details.media_type
        )
        if existing is not None:
            return existing
        item = unsaved_item(details)
        db.add(item)
        await db.flush()
        item_id = stored_id(item)
        db.add_all(
            Season(
                media_item_id=item_id,
                season_num=season.season_num,
                title=season.title,
            )
            for season in details.tracked_seasons
        )
        await db.flush()
        await apply_needs(db, items=[item])
        db.add(item)
        return item

    @asynccontextmanager
    async def _storing(
        self, details: TmdbDetails
    ) -> AsyncGenerator[tuple[AsyncSession, MediaItem]]:
        """Yield a write session with the stored item, under its asset lock.

        A title not stored yet has no downloads to guard, so it takes no lock.
        Queued downloads start once the transaction commits.
        """
        async with self._database.read_session() as db:
            existing = await MediaItemRepository(db).find_by_external_guids(
                _guids(details), details.media_type
            )
        async with (
            self._asset_locks.acquire(existing.id)
            if existing is not None and existing.id is not None
            else nullcontext(),
            self._database.write_session() as db,
        ):
            yield db, await self._stored_item(db, details)
        await self._downloads.committed(db)

    async def _selection_response(
        self, item: MediaItem, source: LibraryChangeSource, queued: QueuedJob | None
    ) -> ItemSelectionResponse:
        """Announce the item and return it with the selection's outcome."""
        read = (
            await emit_library_item_upserted(
                item.id, source, self._publisher, database=self._database
            )
            if item.id is not None
            else None
        )
        if read is None:
            raise NotFoundError("Item not found")
        return ItemSelectionResponse(
            selection=SaveSelectionResponse.of(queued), item=read
        )

    async def save_art(
        self,
        media_type: MediaType,
        tmdb_id: int,
        art_type: ArtType,
        season_num: int | None,
        body: SaveArtRequest,
    ) -> ItemSelectionResponse:
        """Record a TMDB item's artwork, storing the item first if it is new."""
        details = await self._details(media_type, tmdb_id)
        slot_season = _season_num(details, art_type, season_num)
        selection = await self._art.selector.prepare(art_type, body)
        async with self._storing(details) as (db, item):
            target = (
                item
                if slot_season is None
                else (
                    await SeasonRepository(db).map_by_number_for_item(stored_id(item))
                ).get(slot_season)
            )
            if target is None:
                raise InvalidRequestError(
                    f"The stored show has no season {slot_season}."
                )
            queued = await self._art.record_selection(
                db, item, target, art_type, selection
            )
        return await self._selection_response(item, "tmdb.art", queued)

    async def select_theme(
        self, media_type: MediaType, tmdb_id: int, body: SelectThemeRequest
    ) -> ItemSelectionResponse:
        """Record a TMDB item's theme, storing the item first if it is new."""
        details = await self._details(media_type, tmdb_id)
        metadata = await self._themes.video_metadata(body.youtube_id)
        async with self._storing(details) as (db, item):
            queued = await self._themes.record_selection(
                db, item, body.youtube_id, metadata
            )
        return await self._selection_response(item, "tmdb.theme", queued)
