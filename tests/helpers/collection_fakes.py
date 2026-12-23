"""Fakes of what collections work with: servers, sources, art and downloads."""

lazy from collections.abc import Mapping, Sequence
lazy from dataclasses import dataclass, field, replace
lazy from datetime import date
lazy from typing import Any, ClassVar, override

lazy from sqlmodel.ext.asyncio.session import AsyncSession

lazy from overture.config import Settings
lazy from overture.db.models.settings import AppSettings
lazy from overture.db.session import Database
lazy from overture.domain import (
    ArtType,
    AssetScope,
    CollectionMode,
    CollectionOrder,
    FilterField,
    FilterOperator,
    Integration,
    MediaType,
    ServerType,
    TmdbChart,
    TmdbPersonRole,
    TmdbSearchBy,
)
lazy from overture.integrations.arr import (
    ArrClient,
    ArrRequest,
    ArrTagMatches,
    ArrTitle,
)
lazy from overture.integrations.mdblist import MDBListClient, MdblistList
lazy from overture.integrations.proxy import ProxyClientManager
lazy from overture.integrations.tmdb import (
    TMDBClient,
    TmdbCollection,
    TmdbDetails,
    TmdbNamed,
    TmdbNamedKind,
    TmdbPerson,
    TmdbTitle,
)
lazy from overture.media_servers.adapters import (
    CollectionDetails,
    MemberWrite,
    ServerCollection,
    ServerSection,
)
lazy from overture.media_servers.errors import MediaServerError
lazy from overture.media_servers.plex.provider import (
    PlexCollections,
    PlexProvider,
    PlexSmartCollections,
)
lazy from overture.media_servers.registry import ProviderRegistry
lazy from overture.schemas.art import (
    ArtCandidate,
    ArtSourcesResponse,
    SaveCollectionArtRequest,
)
lazy from overture.schemas.collections import ArrTagRead
lazy from overture.schemas.common import Status, StatusResponse
lazy from overture.schemas.criteria import (
    FieldCondition,
    FilterGroup,
)
lazy from overture.schemas.removal import AssetRemoval
lazy from overture.services.art.collection_art import CollectionArtService
lazy from overture.services.collections.service import CollectionsService
lazy from overture.services.downloads.queue import DownloadQueue, JobTarget, QueuedJob
lazy from overture.services.needs import AssetNeeds
lazy from overture.utils.errors import (
    ConflictError,
    UpstreamError,
)
lazy from overture.utils.locks import KeyedLock
lazy from tests.helpers.media_servers import (
    TEST_SERVER_ID,
    server_of,
)
lazy from tests.helpers.runtime_helpers import (
    NoopProviderRegistry,
    RecordingPublisher,
    make_remover,
    unused,
)


class FakeDownloads(DownloadQueue):
    """Records the targets queued."""

    def __init__(self) -> None:
        self.targets: list[JobTarget] = []

    @override
    async def queue_job(
        self, session: AsyncSession, target: JobTarget, *, supersede: bool = True
    ) -> QueuedJob:
        self.targets.append(target)
        return QueuedJob("job-1", created=True)

    @override
    async def cancel_assets(self, session: AsyncSession, scope: AssetScope) -> None:
        pass

    @override
    async def committed(self, session: AsyncSession) -> None:
        pass


class Provider(PlexProvider):
    def __init__(self, app_config: Settings) -> None:
        super().__init__(
            server=server_of(app_config, self.server_type),
            server_id=TEST_SERVER_ID,
            app_config=app_config,
        )
        self.created: list[str] = []
        self.deleted: list[str] = []
        #: Collections someone made on the server, by title, as Overture finds them.
        self.titled: dict[str, ServerCollection] = {}
        self.members: dict[str, list[str]] = {}
        self.options: dict[str, tuple[str, CollectionMode, CollectionOrder, bool]] = {}
        self.sort_titles: dict[str, str | None] = {}
        self.empty: dict[str, bool] = {}
        self.summaries: dict[str, str | None] = {}
        self.smart_filters: dict[str, str] = {}
        self.synced_labels: list[tuple[str, list[str], list[str]]] = []
        #: The labels each item holds, by its ID.
        self.labels: dict[str, set[str]] = {}
        self.refuses_labels = False
        self.choices: dict[str, list[tuple[str, str]]] = {}
        #: The values each item holds per filter field, which a section's list
        #: of the field's values can leave out.
        self.item_choices: dict[tuple[str, str], list[tuple[str, str]]] = {}
        self.fail = False
        #: Whether the server fails to say what a collection holds.
        self.unreadable = False
        #: Libraries the server refuses to make a collection in.
        self.refused_libraries: set[str] = set()
        #: Collections someone deleted on the server behind Overture's back.
        self.gone: set[str] = set()
        self.rejected_updates: set[str] = set()
        self.queries: list[str] = []
        self.hub_orders: list[list[str]] = []
        self.collections = FakeCollections(self)

    @override
    async def _list_sections(self) -> list[ServerSection]:
        return [
            ServerSection("movies", "Movies", MediaType.MOVIE, library_id="1:movies"),
            ServerSection(
                "extra", "Extra movies", MediaType.MOVIE, library_id="1:extra"
            ),
            ServerSection("shows", "Shows", MediaType.SHOW, library_id="1:shows"),
        ]


class JellyfinProvider(Provider):
    """The fake server as Jellyfin, which keeps one collection for every library."""

    server_type: ClassVar[ServerType] = ServerType.JELLYFIN
    collections_span_libraries: ClassVar[bool] = True


class TwoServers(ProviderRegistry):
    """A registry serving the fixture's Plex server and a Jellyfin server beside it."""

    def __init__(
        self, app_config: Settings, plex: Provider, jellyfin: JellyfinProvider
    ) -> None:
        lead, second = plex.server, jellyfin.server
        jellyfin.server_id = 2
        super().__init__(
            app_config=app_config.model_copy(update={"MEDIA_SERVERS": (lead, second)})
        )
        self.attach({lead.key: TEST_SERVER_ID, second.key: 2})
        self._fakes = {TEST_SERVER_ID: plex, 2: jellyfin}

    @override
    def get(self, server_id: int) -> Provider:
        return self._fakes[server_id]


class FakeCollections(PlexCollections):
    """The fake server's collections, recorded on it."""

    def __init__(self, server: Provider) -> None:
        super().__init__(server)
        self._server = server
        # MediaBrowser servers evaluate no filters of their own.
        self.smart = (
            None if server.server_type is ServerType.JELLYFIN else FakeSmart(server)
        )

    @override
    async def create(
        self, library_id: str, title: str, media_type: MediaType, member_ids: list[str]
    ) -> ServerCollection:
        if self._server.fail or library_id in self._server.refused_libraries:
            raise MediaServerError("Create failed")
        self._server.created.append(title)
        identity = str(len(self._server.created))
        self._server.members[identity] = member_ids
        return ServerCollection(
            identity,
            title,
            tuple(member_ids),
            media_type=media_type,
            library_id=library_id,
        )

    @override
    async def find(
        self, library_id: str, title: str, media_type: MediaType
    ) -> ServerCollection | None:
        return self._server.titled.get(title.casefold())

    @override
    async def exists(self, server_collection_id: str) -> bool:
        return server_collection_id not in self._server.gone

    @override
    async def update_details(
        self,
        server_collection_id: str,
        library_id: str,
        details: CollectionDetails,
    ) -> None:
        if server_collection_id in self._server.rejected_updates:
            raise MediaServerError("Server refused this update")
        self._server.options[server_collection_id] = (
            details.title,
            details.mode,
            details.order,
            details.visible_home,
        )
        self._server.sort_titles[server_collection_id] = details.sort_title
        self._server.summaries[server_collection_id] = details.summary
        self._server.empty[server_collection_id] = details.empty

    @override
    async def member_ids(self, server_collection_id: str) -> list[str]:
        if self._server.unreadable:
            raise MediaServerError("Read failed")
        return self._server.members[server_collection_id].copy()

    @override
    async def set_members(
        self,
        server_collection_id: str,
        server_item_ids: list[str],
        *,
        order: CollectionOrder,
        append: bool = False,
    ) -> MemberWrite:
        if self._server.fail:
            raise MediaServerError("Write failed")
        if append:
            wanted = set(server_item_ids)
            server_item_ids = [
                *server_item_ids,
                *(
                    identity
                    for identity in self._server.members[server_collection_id]
                    if identity not in wanted
                ),
            ]
        before = set(self._server.members.get(server_collection_id, []))
        self._server.members[server_collection_id] = server_item_ids
        after = set(server_item_ids)
        return MemberWrite(server_item_ids, len(after - before), len(before - after))

    @override
    async def delete(self, server_collection_id: str) -> None:
        self._server.deleted.append(server_collection_id)


class Lists(MDBListClient):
    def __init__(self) -> None:
        self.ids = [12, 11, 900]
        self.failure = False
        self.closed = False

    @override
    async def tmdb_ids(self, identifier: str, media_type: MediaType) -> list[int]:
        if self.failure:
            raise UpstreamError("Source unavailable")
        return self.ids

    @override
    async def description(self, identifier: str) -> str | None:
        return None

    @override
    async def search_lists(self, query: str) -> list[MdblistList]:
        return [MdblistList(id=5, name=f"{query} picks", user_name="gary", items=9)]

    @override
    async def close(self) -> None:
        self.closed = True


class Tmdb(TMDBClient):
    def __init__(self) -> None:
        self.found = True
        self.error: Exception | None = None
        self.chart_requests: list[tuple[TmdbChart, int, str]] = []
        self.keyword_queries: list[str] = []

    @override
    async def search_named(
        self, kind: TmdbNamedKind, query: str
    ) -> tuple[TmdbNamed, ...]:
        assert kind is TmdbSearchBy.KEYWORD
        self.keyword_queries.append(query)
        return (TmdbNamed(1, "christmas"), TmdbNamed(2, "Christmas Eve"))

    @override
    async def get_collection(self, collection_id: int) -> TmdbCollection | None:
        if self.error is not None:
            raise self.error
        if not self.found:
            return None
        return TmdbCollection(
            collection_id,
            "Saga",
            None,
            (
                TmdbTitle(12, "Second", 2005, date(2005, 1, 1), None),
                TmdbTitle(11, "First", 1995, date(1995, 1, 1), None),
            ),
            overview="Collection overview",
        )

    @override
    async def get_list_ids(
        self, list_id: int, media_type: MediaType
    ) -> tuple[int, ...]:
        if self.error is not None:
            raise self.error
        return (13, 11) if list_id == 1 else (11, 12)

    @override
    async def get_list_description(self, list_id: int) -> str | None:
        return f"List {list_id}"

    @override
    async def get_chart_ids(
        self, media_type: MediaType, chart: TmdbChart, limit: int, region: str
    ) -> tuple[int, ...]:
        self.chart_requests.append((chart, limit, region))
        return (13, 12, 99)[:limit]

    @override
    async def get_details(
        self, media_type: MediaType, tmdb_id: int
    ) -> TmdbDetails | None:
        return TmdbDetails(
            media_type,
            tmdb_id,
            f"Missing {tmdb_id}",
            2020,
            7000 + tmdb_id,
            None,
            None,
            None,
            (),
        )

    @override
    async def get_person(self, person_id: int) -> TmdbPerson | None:
        if not self.found:
            return None
        return TmdbPerson(
            person_id, "Director Name", "Directing", None, "Person biography"
        )

    @override
    async def get_person_credits(
        self,
        person_id: int,
        media_type: MediaType,
        roles: frozenset[TmdbPersonRole] | set[TmdbPersonRole],
    ) -> tuple[int, ...]:
        if not self.found:
            return ()
        return (11, 13)


class Art(CollectionArtService):
    def __init__(self) -> None:
        self.offered: dict[str, list[ArtCandidate]] = {
            "plex": [ArtCandidate(url="https://plex.test/art.jpg")],
            "tmdb": [ArtCandidate(url="https://example.test/poster.jpg")],
        }
        self.urls: list[str | None] = []
        self.selections: list[ArtType] = []
        self.generated: list[ArtType] = []
        #: Whether each generated poster showed its title alone.
        self.title_only: list[bool] = []
        self.removed: list[tuple[int, ArtType | None, AssetRemoval]] = []
        self.fail = False

    @override
    async def remove(
        self, collection_id: int, art_type: ArtType | None, removal: AssetRemoval
    ) -> StatusResponse:
        self.removed.append((collection_id, art_type, removal))
        return StatusResponse(status=Status.OK)

    @override
    async def found(self, collection_id: int, art_type: ArtType) -> ArtSourcesResponse:
        if self.fail:
            raise UpstreamError("Artwork source unavailable")
        return ArtSourcesResponse(sources=self.offered)

    @override
    async def apply(
        self,
        collection_id: int,
        art_type: ArtType,
        body: SaveCollectionArtRequest,
    ) -> StatusResponse:
        self.selections.append(art_type)
        self.urls.append(body.url)
        if body.generated is not None:
            self.generated.append(art_type)
            self.title_only.append(body.title_only)
        return StatusResponse(status=Status.OK)

    @override
    async def reupload(self, collection_id: int, art_type: ArtType) -> None:
        self.selections.append(art_type)


class FakeArrClient(ArrClient):
    def __init__(self, tag_id: int, label: str) -> None:
        self._kind = Integration.RADARR if tag_id == 1 else Integration.SONARR
        self._tag = ArrTagRead(id=tag_id, label=label)
        self._configured = True
        self.closed = False
        self.held = [
            ArrTitle(
                id=1,
                tmdb_id=11,
                tvdb_id=None,
                imdb_id=None,
                tags=frozenset({77}),
                path="/data/movies/Manual (2001)",
            )
        ]
        self.added: list[tuple[int, ArrRequest]] = []
        self.tag_edits: list[tuple[int, list[int], bool]] = []
        self.tag_labels: list[str] = []

    @override
    async def titles(self) -> list[ArrTitle]:
        if not self.configured:
            raise ConflictError(self._kind.setup)
        return self.held

    @override
    async def add(self, external_id: int, request: ArrRequest) -> None:
        self.added.append((external_id, request))

    @override
    async def tag_id(self, label: str) -> int:
        self.tag_labels.append(label)
        return 77

    @override
    async def edit_tag(
        self, tag_id: int, title_ids: Sequence[int], *, add: bool
    ) -> None:
        self.tag_edits.append((tag_id, list(title_ids), add))

    @override
    async def quality_profiles(self) -> list[ArrTagRead]:
        return [ArrTagRead(id=4, label="HD")]

    @override
    async def root_folders(self) -> list[str]:
        return ["/data/kids/", "/data/movies/"]

    @override
    async def list_tags(self) -> list[ArrTagRead]:
        return [self._tag]

    @override
    async def external_ids_for_tags(self, tag_names: Sequence[str]) -> ArrTagMatches:
        return ArrTagMatches(
            tmdb_ids=(11, 12),
            tvdb_ids=(201,),
            imdb_ids=("tt9999999",),
        )

    @override
    async def close(self) -> None:
        self.closed = True


@dataclass(slots=True)
class Manager:
    service: CollectionsService
    provider: Provider
    lists: Lists
    tmdb: Tmdb
    publisher: RecordingPublisher
    art: Art
    downloads: FakeDownloads
    asset_locks: KeyedLock[int | str]
    radarr: FakeArrClient
    database: Database
    ids: list[int] = field(default_factory=list[int])


def collections_service(
    database: Database,
    app_config: Settings,
    provider: Provider,
    *,
    registry: ProviderRegistry | None = None,
    **parts: Any,
) -> CollectionsService:
    """The collections service over *provider*, its other *parts* faked unless given."""
    registry = registry or NoopProviderRegistry(provider)
    collaborators: dict[str, Any] = {
        "database": database,
        "app_config": app_config,
        "provider_registry": registry,
        "needs": AssetNeeds(database=database, provider_registry=registry),
        "publisher": RecordingPublisher(),
        "downloads": FakeDownloads(),
        "asset_locks": KeyedLock[int | str](),
        "proxy_clients": unused(ProxyClientManager),
        "tmdb": Tmdb(),
        "mdblist": Lists(),
        "remover": make_remover(provider, app_config=app_config, database=database),
        "art": Art(),
        "radarr": FakeArrClient(1, "4k"),
        "sonarr": FakeArrClient(2, "anime"),
        **parts,
    }
    return CollectionsService(**collaborators)


def beside(
    manager: Manager,
    app_config: Settings,
    provider: Provider | None = None,
    registry: ProviderRegistry | None = None,
) -> Manager:
    """The fixture's collections, served by another *provider*: Jellyfin by default."""
    provider = provider or JellyfinProvider(app_config)
    return replace(
        manager,
        provider=provider,
        service=collections_service(
            manager.database,
            app_config,
            provider,
            registry=registry,
            publisher=manager.publisher,
            downloads=manager.downloads,
            asset_locks=manager.asset_locks,
            tmdb=manager.tmdb,
            mdblist=manager.lists,
            art=manager.art,
        ),
    )


def where(
    field: FilterField, operator: FilterOperator, value: str | float | bool
) -> FilterGroup:
    return FilterGroup(
        conditions=[FieldCondition(field=field, operator=operator, value=value)]
    )


def settings_row(**values: object) -> AppSettings:
    """The settings row, with groups optional unless a test asks for them."""
    return AppSettings.model_validate({"id": 1, **_POLICY, **values})


class FakeSmart(PlexSmartCollections):
    """The fake server's own filters, recorded on it."""

    def __init__(self, server: Provider) -> None:
        super().__init__(server)
        self._server = server

    @override
    async def create(
        self, library_id: str, title: str, media_type: MediaType, filter_query: str
    ) -> ServerCollection:
        if self._server.fail:
            raise MediaServerError("Smart create failed")
        self._server.created.append(title)
        identity = str(len(self._server.created))
        self._server.members[identity] = []
        self._server.smart_filters[identity] = filter_query
        return ServerCollection(
            identity,
            title,
            (),
            media_type=media_type,
            library_id=library_id,
            smart=True,
        )

    @override
    async def filter_of(self, server_collection_id: str) -> str:
        return self._server.smart_filters[server_collection_id]

    @override
    async def update_filter(
        self,
        server_collection_id: str,
        library_id: str,
        media_type: MediaType,
        filter_query: str,
    ) -> None:
        self._server.smart_filters[server_collection_id] = filter_query

    @override
    async def filter_choices(
        self, library_id: str, media_type: MediaType, field: str
    ) -> list[tuple[str, str]]:
        return self._server.choices.get(field, [])

    @override
    async def item_filter_choices(
        self, server_item_id: str, field: str
    ) -> list[tuple[str, str]]:
        return self._server.item_choices.get((server_item_id, field), [])

    @override
    async def find_matching(
        self, library_id: str, media_type: MediaType, filter_query: str, size: int
    ) -> tuple[int, list[str]]:
        self._server.queries.append(filter_query)
        return (3 if "eng" in filter_query else 1), ["m0", "m1"][:size]

    @override
    async def order_hubs(
        self, library_id: str, server_collection_ids: Sequence[str]
    ) -> None:
        self._server.hub_orders.append(list(server_collection_ids))

    @override
    async def sync_labels(
        self,
        library_id: str,
        media_type: MediaType,
        label: str,
        *,
        add: Mapping[str, Sequence[str]],
        remove_ids: list[str],
    ) -> None:
        if self._server.refuses_labels:
            raise MediaServerError("Label refused")
        self._server.synced_labels.append((label, sorted(add), remove_ids))
        # Plex replaces an item's labels with those it is sent.
        for item_id, others in add.items():
            self._server.labels[item_id] = {*others, label}
        for item_id in remove_ids:
            self._server.labels[item_id].discard(label)


#: The collection policy these tests are written against.
_POLICY = {
    "collection_minimum_items": 1,
    "collection_delete_below_minimum": False,
    "collection_delete_when_inactive": False,
    "collection_sync_enabled": True,
}
