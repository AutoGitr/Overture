"""Fakes of what collections work with: servers, sources, art and downloads."""

lazy from collections.abc import Mapping, Sequence
lazy from dataclasses import dataclass, field, replace
lazy from typing import Any, ClassVar, override

lazy from overture.config import Settings
lazy from overture.db.models.settings import AppSettings
lazy from overture.db.session import Database
lazy from overture.domain import (
    ArtType,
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
lazy from overture.integrations.tmdb import (
    TMDBClient,
    TmdbNamedKind,
)
lazy from overture.integrations.tmdb_wire import (
    CollectionAnswer,
    DetailsAnswer,
    FoundRecord,
    PersonRecord,
    TitleRecord,
)
lazy from overture.media_servers.adapters import (
    CollectionDetails,
    MemberWrite,
    PlacedCollection,
    ServerSection,
)
lazy from overture.media_servers.errors import MediaServerError
lazy from overture.media_servers.plex.collections import (
    PlexCollections,
    PlexSmartCollections,
)
lazy from overture.media_servers.plex.provider import PlexProvider
lazy from overture.media_servers.registry import ProviderRegistry
lazy from overture.schemas.art import (
    ArtCandidate,
    SaveCollectionArtRequest,
)
lazy from overture.schemas.collections import ArrTagRead
lazy from overture.schemas.common import Status, StatusResponse
lazy from overture.schemas.criteria import (
    FilterGroup,
)
lazy from overture.schemas.removal import AssetRemoval
lazy from overture.services.art.candidates import CandidateSources
lazy from overture.services.art.collection_art import CollectionArtService
lazy from overture.services.collections.service import CollectionsService
lazy from overture.services.downloads.queue import DownloadQueue
lazy from overture.services.needs import AssetNeeds
lazy from overture.services.servers.images import RemoteImages
lazy from overture.utils.errors import (
    ConflictError,
    UpstreamError,
)
lazy from overture.utils.locks import KeyedLock
lazy from tests.helpers.collection_helpers import on_field
lazy from tests.helpers.media_servers import (
    TEST_SERVER_ID,
    server_of,
)
lazy from tests.helpers.runtime_helpers import (
    NoopProviderRegistry,
    RecordingPublisher,
    idle_downloads,
    make_remover,
    unused,
)

#: The type of titles each of the fake servers' libraries holds.
_LIBRARY_TYPES = {
    "1:movies": MediaType.MOVIE,
    "1:extra": MediaType.MOVIE,
    "1:shows": MediaType.SHOW,
    "2:movies": MediaType.MOVIE,
}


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
        self.titled: dict[str, PlacedCollection] = {}
        self.members: dict[str, list[str]] = {}
        #: The order each collection's members were last sent in.
        self.member_orders: dict[str, CollectionOrder] = {}
        #: The library each collection Overture made is in.
        self.homes: dict[str, str] = {}
        #: What each collection was last sent besides its members.
        self.sent: dict[str, CollectionDetails] = {}
        self.smart_filters: dict[str, str] = {}
        #: What the server's own filters select, for a smart collection.
        self.selected: list[str] = []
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
        self.hub_orders: list[tuple[str, list[str]]] = []
        self.collections = FakeCollections(self)

    def make(
        self, library_id: str, title: str, media_type: MediaType, member_ids: list[str]
    ) -> str:
        """Make a collection, as a server does, and return its ID."""
        self.check_library(library_id, media_type)
        self.created.append(title)
        identity = str(len(self.created))
        self.homes[identity] = library_id
        self.members[identity] = member_ids
        return identity

    def check_library(self, library_id: str, media_type: MediaType) -> None:
        """A server finds nothing of another type than its library holds."""
        assert media_type is _LIBRARY_TYPES[library_id]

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
        self._providers = {TEST_SERVER_ID: plex, 2: jellyfin}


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
    ) -> PlacedCollection:
        if self._server.fail or library_id in self._server.refused_libraries:
            raise MediaServerError("Create failed")
        # One request holds only so many members; the rest are added after it.
        return PlacedCollection(
            self._server.make(library_id, title, media_type, member_ids[:1])
        )

    @override
    async def find(self, library_id: str, title: str) -> PlacedCollection | None:
        assert library_id in _LIBRARY_TYPES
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
        assert library_id == self._server.homes.get(server_collection_id, library_id)
        self._server.sent[server_collection_id] = details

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
        self._server.member_orders[server_collection_id] = order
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
        #: What each list was read for, in order.
        self.media_types: list[MediaType] = []
        self.failure = False
        self.closed = False

    @override
    async def tmdb_ids(self, identifier: str, media_type: MediaType) -> list[int]:
        if self.failure:
            raise UpstreamError("Source unavailable")
        self.media_types.append(media_type)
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
    ) -> tuple[FoundRecord, ...]:
        assert kind is TmdbSearchBy.KEYWORD
        self.keyword_queries.append(query)
        return tuple(
            FoundRecord.model_validate({"id": tmdb_id, "name": name})
            for tmdb_id, name in ((1, "christmas"), (2, "Christmas Eve"))
        )

    @override
    async def get_collection(self, collection_id: int) -> CollectionAnswer | None:
        if self.error is not None:
            raise self.error
        if not self.found:
            return None
        return CollectionAnswer.model_validate(
            {
                "id": collection_id,
                "name": "Saga",
                "parts": [
                    {"id": 12, "title": "Second", "release_date": "2005-01-01"},
                    {"id": 11, "title": "First", "release_date": "1995-01-01"},
                ],
                "overview": "Collection overview",
            }
        )

    @override
    async def list_titles(
        self, list_id: int, media_type: MediaType
    ) -> tuple[TitleRecord, ...]:
        if self.error is not None:
            raise self.error
        return tuple(
            TitleRecord.model_validate({"id": tmdb_id})
            for tmdb_id in ((13, 11) if list_id == 1 else (11, 12))
        )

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
    ) -> DetailsAnswer | None:
        return DetailsAnswer.model_validate(
            {
                "id": tmdb_id,
                "title": f"Missing {tmdb_id}",
                "release_date": "2020-01-01",
                "external_ids": {"tvdb_id": 7000 + tmdb_id},
            }
        )

    @override
    async def get_person(self, person_id: int) -> PersonRecord | None:
        if not self.found:
            return None
        return PersonRecord.model_validate(
            {
                "id": person_id,
                "name": "Director Name",
                "known_for_department": "Directing",
                "biography": "Person biography",
            }
        )

    @override
    async def get_person_credits(
        self, person_id: int, media_type: MediaType, roles: frozenset[TmdbPersonRole]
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
    ) -> None:
        self.removed.append((collection_id, art_type, removal))

    @override
    async def found(self, collection_id: int, art_type: ArtType) -> CandidateSources:
        if self.fail:
            raise UpstreamError("Artwork source unavailable")
        return CandidateSources(self.offered)

    @override
    async def save(
        self,
        collection_id: int,
        art_type: ArtType,
        body: SaveCollectionArtRequest,
        *,
        wait: bool = False,
    ) -> StatusResponse:
        if self.fail:
            raise UpstreamError("Artwork source unavailable")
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
    downloads: DownloadQueue
    asset_locks: KeyedLock[int | str]
    radarr: FakeArrClient
    sonarr: FakeArrClient
    database: Database
    ids: list[int] = field(default_factory=list[int])


def collections_service(
    database: Database,
    app_config: Settings,
    provider: Any,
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
        "downloads": idle_downloads(),
        "asset_locks": KeyedLock[int | str](),
        "images": unused(RemoteImages),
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
            radarr=manager.radarr,
            sonarr=manager.sonarr,
        ),
    )


def where(
    field: FilterField, operator: FilterOperator, value: str | float | bool
) -> FilterGroup:
    return FilterGroup(conditions=[on_field(field, operator, value)])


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
    ) -> PlacedCollection:
        if self._server.fail:
            raise MediaServerError("Smart create failed")
        identity = self._server.make(
            library_id, title, media_type, [*self._server.selected]
        )
        self._server.smart_filters[identity] = filter_query
        return PlacedCollection(identity, smart=True)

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
        self._server.check_library(library_id, media_type)
        assert server_collection_id in self._server.smart_filters
        self._server.smart_filters[server_collection_id] = filter_query
        self._server.members[server_collection_id] = [*self._server.selected]

    @override
    async def filter_choices(
        self, library_id: str, media_type: MediaType, field: str
    ) -> list[tuple[str, str]]:
        self._server.check_library(library_id, media_type)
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
        self._server.hub_orders.append((library_id, list(server_collection_ids)))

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
        self._server.check_library(library_id, media_type)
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
