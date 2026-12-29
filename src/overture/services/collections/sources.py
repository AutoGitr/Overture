"""Resolve source conditions against TMDB, MDBList, Radarr and Sonarr."""

lazy from collections.abc import Sequence
lazy from dataclasses import dataclass

lazy from overture.config import Settings
lazy from overture.db.models.settings import get_app_settings
lazy from overture.db.session import Database
lazy from overture.domain import (
    FilterOperator,
    Integration,
    MediaType,
    SourceType,
    TmdbSearchBy,
)
lazy from overture.integrations.arr import ArrClient
lazy from overture.integrations.mdblist import MDBListClient, MdblistList
lazy from overture.integrations.tmdb import TMDBClient
lazy from overture.repositories.collection_items import CollectionItem
lazy from overture.schemas.collections import CollectionLibraryCriteria
lazy from overture.schemas.criteria import (
    CollectionSource,
    ListingSource,
    MdblistSource,
    RadarrTagSource,
    SonarrTagSource,
    TmdbChartSource,
    TmdbCollectionSource,
    TmdbItemSource,
    TmdbListSource,
    TmdbPersonSource,
)
lazy from overture.utils.errors import (
    InvalidRequestError,
    NotFoundError,
)


@dataclass(frozen=True, slots=True, kw_only=True)
class SourceSpec:
    """What a source is called, reads and holds."""

    label: str
    #: The integration it reads its titles from; None when it names them itself.
    integration: Integration | None = None
    #: The only media type it holds; None when it holds both.
    only: MediaType | None = None

    def holds(self, media_type: MediaType) -> bool:
        """Whether it holds titles of the media type at all, configured or not."""
        return self.only in {None, media_type}


SOURCES: frozendict[SourceType, SourceSpec] = frozendict(
    {
        SourceType.TMDB_COLLECTION: SourceSpec(
            label="TMDB franchise", integration=Integration.TMDB, only=MediaType.MOVIE
        ),
        SourceType.TMDB_ITEM: SourceSpec(label="TMDB title list"),
        SourceType.TMDB_LIST: SourceSpec(
            label="TMDB list", integration=Integration.TMDB
        ),
        SourceType.TMDB_PERSON: SourceSpec(
            label="TMDB person", integration=Integration.TMDB
        ),
        SourceType.TMDB_CHART: SourceSpec(
            label="TMDB chart", integration=Integration.TMDB
        ),
        SourceType.MDBLIST: SourceSpec(
            label="MDBList", integration=Integration.MDBLIST
        ),
        SourceType.RADARR_TAG: SourceSpec(
            label="Radarr tags", integration=Integration.RADARR, only=MediaType.MOVIE
        ),
        SourceType.SONARR_TAG: SourceSpec(
            label="Sonarr tags", integration=Integration.SONARR, only=MediaType.SHOW
        ),
    }
)


class SourceResolver:
    """Own the external clients sources read, and resolve sources to items."""

    def __init__(
        self,
        *,
        database: Database,
        app_config: Settings,
        tmdb: TMDBClient,
        mdblist: MDBListClient,
        radarr: ArrClient | None = None,
        sonarr: ArrClient | None = None,
    ) -> None:
        self._database = database
        self._config = app_config
        self._tmdb = tmdb
        self._mdblist = mdblist
        self._radarr = radarr or ArrClient(
            kind=Integration.RADARR,
            base_url=app_config.RADARR_URL,
            api_key=app_config.RADARR_API_KEY,
            verify_tls=app_config.RADARR_VERIFY_TLS,
        )
        self._sonarr = sonarr or ArrClient(
            kind=Integration.SONARR,
            base_url=app_config.SONARR_URL,
            api_key=app_config.SONARR_API_KEY,
            verify_tls=app_config.SONARR_VERIFY_TLS,
        )

    async def close(self) -> None:
        """Close the clients this resolver owns."""
        await self._mdblist.close()
        await self._radarr.close()
        await self._sonarr.close()

    def unavailable(self, source: SourceType, media_type: MediaType) -> str | None:
        """Why a source cannot select items of the media type, if it cannot."""
        spec = SOURCES[source]
        if spec.only and not spec.holds(media_type):
            return f"{spec.label} select {spec.only.plural} only"
        return self.setup(spec.integration) if spec.integration else None

    def setup(self, integration: Integration) -> str | None:
        """What to set up before the integration can be used; None once it is."""
        return None if self.configured(integration) else integration.setup

    def configured(self, integration: Integration) -> bool:
        """Whether the integration is set up."""
        return {
            Integration.TMDB: self._config.tmdb_configured,
            Integration.MDBLIST: self._config.mdblist_configured,
            Integration.RADARR: self._radarr.configured,
            Integration.SONARR: self._sonarr.configured,
        }[integration]

    def require(self, source: SourceType, media_type: MediaType) -> None:
        """Reject a source that cannot select items of the media type."""
        if reason := self.unavailable(source, media_type):
            raise InvalidRequestError(reason)

    def arr(self, media_type: MediaType) -> ArrClient:
        """Radarr for movies, Sonarr for shows."""
        return self._radarr if media_type is MediaType.MOVIE else self._sonarr

    async def tmdb_keywords(self, query: str) -> tuple[str, ...]:
        """TMDB keywords named like *query*, none without a TMDB token."""
        if not self._config.tmdb_configured:
            return ()
        found = await self._tmdb.search_named(TmdbSearchBy.KEYWORD, query)
        return tuple(keyword.name for keyword in found)

    async def mdblist_lists(self, query: str) -> list[MdblistList]:
        """Public MDBList lists named like *query*."""
        return await self._mdblist.search_lists(query)

    async def summary(
        self, libraries: Sequence[CollectionLibraryCriteria]
    ) -> str | None:
        """The description of the first list the criteria include, if it has one.

        TMDB franchises and lists have overviews, MDBList lists their
        description and people their biography.
        """
        for condition in (
            found
            for library in libraries
            for found in library.criteria.source_conditions()
        ):
            if condition.operator is not FilterOperator.IS:
                continue
            match condition.source:
                case TmdbCollectionSource(collection_id=identity):
                    franchise = await self._tmdb.get_collection(identity)
                    text = franchise.overview if franchise else None
                case TmdbListSource(list_ids=[identity, *_]):
                    text = await self._tmdb.get_list_description(identity)
                case TmdbPersonSource(person_id=identity):
                    person = await self._tmdb.get_person(identity)
                    text = person.biography if person else None
                case MdblistSource(identifiers=[identity, *_]):
                    text = await self._mdblist.description(identity)
                case _:
                    continue
            if text:
                return text
        return None

    async def resolve(
        self,
        source: CollectionSource,
        media_type: MediaType,
        items: Sequence[CollectionItem],
    ) -> list[int]:
        """Return the IDs of the library items the source holds, in source order.

        Every source is read completely before membership changes, so a failed
        read raises instead of emptying the collection.
        """
        if isinstance(source, RadarrTagSource | SonarrTagSource):
            client = (
                self._radarr if isinstance(source, RadarrTagSource) else self._sonarr
            )
            matches = await client.external_ids_for_tags(source.tags)
            tmdb = set(matches.tmdb_ids)
            tvdb = set(matches.tvdb_ids)
            imdb = set(matches.imdb_ids)
            return [
                item.id
                for item in items
                if item.tmdb_id in tmdb or item.tvdb_id in tvdb or item.imdb_id in imdb
            ]
        ranked = await self.tmdb_ids(source, media_type)
        rank = {tmdb_id: index for index, tmdb_id in enumerate(dict.fromkeys(ranked))}
        return [
            item.id
            for item in sorted(
                (item for item in items if item.tmdb_id in rank),
                key=lambda item: (rank[item.tmdb_id or 0], item.id),
            )
        ]

    async def tmdb_ids(
        self,
        source: ListingSource,
        media_type: MediaType,
    ) -> list[int]:
        """The TMDB IDs a list holds, in its order, in the library or not."""
        match source:
            case TmdbCollectionSource():
                franchise = await self._tmdb.get_collection(source.collection_id)
                if franchise is None:
                    raise NotFoundError(
                        "TMDB collection not found; membership was kept"
                    )
                return [part.tmdb_id for part in franchise.parts]
            case TmdbChartSource():
                async with self._database.read_session() as session:
                    region = (await get_app_settings(session)).tmdb_region
                return list(
                    await self._tmdb.get_chart_ids(
                        media_type, source.chart, source.limit, region
                    )
                )
            case MdblistSource():
                return [
                    tmdb_id
                    for identifier in source.identifiers
                    for tmdb_id in await self._mdblist.tmdb_ids(identifier, media_type)
                ]
            case TmdbListSource():
                return [
                    title.tmdb_id
                    for list_id in source.list_ids
                    for title in await self._tmdb.list_titles(list_id, media_type)
                ]
            case TmdbItemSource():
                return list(source.tmdb_ids)
            case _:
                return list(
                    await self._tmdb.get_person_credits(
                        source.person_id, media_type, frozenset(source.roles)
                    )
                )

    async def franchise_name(self, collection_id: int) -> str | None:
        """The TMDB name of a franchise, which TMDB's client memoizes."""
        franchise = await self._tmdb.get_collection(collection_id)
        return franchise.title if franchise else None
