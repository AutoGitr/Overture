"""Helpers for direct route tests that need a runtime dependency."""

lazy import asyncio
lazy import contextlib
lazy from collections.abc import (
    AsyncGenerator,
    Awaitable,
    Callable,
    Generator,
    Iterable,
    Sequence,
)
lazy from contextlib import asynccontextmanager, contextmanager
lazy from datetime import UTC, datetime
lazy from pathlib import Path
lazy from tempfile import mkdtemp
lazy from typing import Any, NamedTuple, Protocol, cast, override
lazy from uuid import uuid4

lazy import httpx2
lazy from sqlmodel.ext.asyncio.session import AsyncSession

lazy from overture.config import MediaServerConfig, Settings
lazy from overture.db.session import Database
lazy from overture.domain import (
    ArtLanguageFilter,
    ArtType,
    CatalogMediaType,
    JobKind,
    LifecycleStatus,
    MediaType,
    ServerAsset,
    ServerType,
)
lazy from overture.integrations.mdblist import MDBListClient
lazy from overture.integrations.mediux import MediuxClient
lazy from overture.integrations.proxy import ProxyClientManager
lazy from overture.integrations.tmdb import TMDBClient
lazy from overture.jobs import results as job_results
lazy from overture.jobs.registry import BackgroundJobRegistry
lazy from overture.jobs.runner import JobContext, JobPersistence
lazy from overture.jobs.slot import JobSnapshot, ManagedBackgroundJob
lazy from overture.media_servers.adapters import ServerItem, ServerSection
lazy from overture.media_servers.health import (
    MediaServerHealthTracker,
)
lazy from overture.media_servers.registry import ProviderRegistry
lazy from overture.runtime import RuntimeServices
lazy from overture.runtime_paths import (
    database_path,
    image_cache_path,
    uploads_path,
)
lazy from overture.schemas.art import ArtCandidate
lazy from overture.schemas.base import StrictBaseModel
lazy from overture.schemas.catalog import (
    CatalogStatus,
)
lazy from overture.schemas.common import JobEnvelope, Status, StatusResponse
lazy from overture.schemas.downloads import DownloadJobEvent
lazy from overture.schemas.renamer import AssetIssue
lazy from overture.schemas.schedules import ScheduleWrite
lazy from overture.schemas.settings import ConnectivityStatusResponse
lazy from overture.schemas.sync import SyncRunRequest
lazy from overture.schemas.themes import ThemeSearchResult
lazy from overture.services.art.candidates import ArtCandidates
lazy from overture.services.art.choice import ArtSelector
lazy from overture.services.art.collection_art import CollectionArtService
lazy from overture.services.art.matcher import ArtMatcher
lazy from overture.services.art.service import ArtService
lazy from overture.services.art_sets import ArtSets
lazy from overture.services.assets import AssetsService
lazy from overture.services.audit.service import AuditService
lazy from overture.services.auth.service import AuthService
lazy from overture.services.backup.files import BackupStore
lazy from overture.services.backup.service import BackupService
lazy from overture.services.catalog.browse import CatalogBrowser
lazy from overture.services.catalog.service import CatalogService
lazy from overture.services.collections.service import CollectionsService
lazy from overture.services.downloads.art import DownloadArtHandler
lazy from overture.services.downloads.events import DownloadEventPublisher
lazy from overture.services.downloads.queue import DownloadQueue, QueuedJob
lazy from overture.services.downloads.runner import DownloadRunner
lazy from overture.services.downloads.theme import DownloadThemeHandler
lazy from overture.services.downloads.watch import DownloadWatch
lazy from overture.services.downloads.youtube import ThemeAudio, YouTubeResolver
lazy from overture.services.health import get_service_status
lazy from overture.services.image_workers import ImageWorkers
lazy from overture.services.library import LibraryService
lazy from overture.services.local_assets.service import LocalAssets
lazy from overture.services.needs import AssetNeeds
lazy from overture.services.notifications import NotificationSettings, RunNotifier
lazy from overture.services.removal import AssetRemover
lazy from overture.services.renamer.service import RenamerService
lazy from overture.services.schedules.named import NamedSchedules
lazy from overture.services.schedules.scheduler import SchedulerService
lazy from overture.services.servers.copies import ServerCopies
lazy from overture.services.stats import StatsService
lazy from overture.services.storage.assets import AssetStorage
lazy from overture.services.storage.image_cache import ImageCache
lazy from overture.services.storage.uploads import ArtUploads
lazy from overture.services.sync.engine import SyncEngine
lazy from overture.services.sync.tmdb_enrichment import TmdbEnrichment
lazy from overture.services.themes import ThemesService
lazy from overture.services.tmdb_items import TmdbItemsService
lazy from overture.utils.errors import ConflictError
lazy from overture.utils.security import Redactor
lazy from overture.ws.connection_manager import ConnectionManager
lazy from overture.ws.events import EventPublisher, event_model, validate_event_payload
lazy from tests.helpers.media_servers import (
    TEST_SERVER,
    TEST_SERVER_ID,
    attached_registry,
)
lazy from tests.helpers.mediux import no_mediux
lazy from tests.helpers.publishers import NullEventPublisher


class _PersistedRow(Protocol):
    """A model row whose primary key is optional until it is flushed."""

    id: int | None


def row_id(row: _PersistedRow) -> int:
    """Return a row's primary key, failing the test when it has none.

    Model ids are ``int | None`` because a row exists before the database
    assigns one. A test that built or flushed the row knows better, and the
    service it calls wants an ``int``.
    """
    assert row.id is not None
    return row.id


class SessionDatabase(Database):
    """Inject a controlled session factory while retaining transaction semantics."""

    def __init__(self, factory: Any) -> None:
        self._factory = factory
        self.write_lock = asyncio.Lock()
        self._engine = None
        self._write_engine = None
        self._commits = 0

    @override
    @asynccontextmanager
    async def read_session(self) -> AsyncGenerator[AsyncSession]:
        async with self._factory() as session:
            yield session

    @override
    @asynccontextmanager
    async def write_session(self) -> AsyncGenerator[AsyncSession]:
        async with self.write_lock, self._factory() as session:
            try:
                yield session
            except BaseException:
                if session.in_transaction():
                    await session.rollback()
                raise
            else:
                await session.commit()
                self._commits += 1


def database_for(factory: Any) -> Database:
    """Build an isolated session source for a service test."""
    return SessionDatabase(factory)


def one_session(session: AsyncSession) -> Any:
    """Return a factory that hands every caller the same open session."""

    @asynccontextmanager
    async def factory() -> AsyncGenerator[AsyncSession]:
        yield session

    return factory


class _UnusedDependency:
    """Fails loudly if a test touches a dependency it declared unused."""

    def __init__(self, label: str) -> None:
        self._label = label

    def __getattr__(self, attr: str) -> Any:
        raise AssertionError(
            f"{self._label} was declared unused by this test but {attr!r} was called"
        )


def unused[T](protocol: type[T], label: str | None = None) -> T:
    """Return a stand-in for a dependency the code path under test never uses.

    Typed as the protocol the parameter expects, so the injection seam stays
    type-checked instead of being widened to ``None`` or ``object()``. Any
    actual use raises immediately rather than failing further down.
    """
    name = label or getattr(protocol, "__name__", "dependency")
    return cast("T", _UnusedDependency(name))


def make_server_copies(
    *,
    app_config: Settings,
    image_clients: ProxyClientManager | None = None,
    config_dir: Path | None = None,
    uploads: ArtUploads | None = None,
    image_workers: ImageWorkers | None = None,
) -> ServerCopies:
    """Read server copies with whatever a test hands in; the rest is unused."""
    return ServerCopies(
        image_workers=image_workers or ImageWorkers(app_config.IMAGE_WORKERS),
        image_clients=image_clients or unused(ProxyClientManager),
        uploads=uploads or unused(ArtUploads),
        config_dir=config_dir or app_config.OVERTURE_CONFIG_DIR,
    )


def art_service(
    *,
    app_config: Settings,
    database: Database,
    asset_storage: AssetStorage,
    matcher: ArtMatcher,
    image_workers: ImageWorkers,
    downloads: DownloadQueue,
    publisher: EventPublisher,
    provider_registry: ProviderRegistry,
    candidates: ArtCandidates,
    image_clients: ProxyClientManager,
    image_cache: ImageCache,
    remover: AssetRemover,
    local_assets: LocalAssets | None = None,
) -> ArtService:
    """Build the artwork services from their collaborators, as the runtime does."""
    uploads = ArtUploads(image_cache=image_cache, image_workers=image_workers)
    selector = ArtSelector(
        app_config=app_config,
        database=database,
        provider_registry=provider_registry,
        image_clients=image_clients,
        uploads=uploads,
    )
    return ArtService(
        database=database,
        asset_storage=asset_storage,
        matcher=matcher,
        downloads=downloads,
        publisher=publisher,
        candidates=candidates,
        uploads=uploads,
        selector=selector,
        collections=CollectionArtService(
            app_config=app_config,
            database=database,
            asset_locks=asset_storage.asset_locks,
            matcher=matcher,
            image_workers=image_workers,
            publisher=publisher,
            provider_registry=provider_registry,
            candidates=candidates,
            image_clients=image_clients,
            image_cache=image_cache,
            selector=selector,
            uploads=uploads,
            remover=remover,
            server_copies=make_server_copies(
                app_config=app_config,
                image_clients=image_clients,
                uploads=uploads,
                image_workers=image_workers,
            ),
        ),
        remover=remover,
        local_assets=local_assets or unused(LocalAssets),
    )


class NoopProviderRegistry(ProviderRegistry):
    """A registry serving one caller-supplied provider as the test server, or none.

    *collections* says whether the provider stands for a server that has
    collections. The provider is given the test server's number and
    configuration when it has none of its own.
    """

    def __init__(
        self, provider: Any | None = None, *, collections: bool = True
    ) -> None:
        server = getattr(provider, "server", None)
        self._test_server = (
            server if isinstance(server, MediaServerConfig) else TEST_SERVER
        )
        self._provider = provider
        self._collections = collections
        self._health_tracker = MediaServerHealthTracker()
        if provider is not None:
            for name, value in (
                ("server_id", TEST_SERVER_ID),
                ("server", self._test_server),
                ("health", self._health_tracker),
            ):
                if not isinstance(getattr(provider, name, None), type(value)):
                    with contextlib.suppress(AttributeError):
                        setattr(provider, name, value)

    @property
    @override
    def servers(self) -> tuple[MediaServerConfig, ...]:
        return (self._test_server,)

    @override
    def server_ids(self) -> list[int]:
        return [TEST_SERVER_ID]

    @override
    def get(self, server_id: int) -> Any:
        if self._provider is None:
            raise AssertionError("This test configured no media server provider")
        return self._provider

    @override
    def configured_server_id(self, server_id: int) -> bool:
        return server_id == TEST_SERVER_ID

    @override
    def type_of(self, server_id: int) -> ServerType:
        if not self.configured_server_id(server_id):
            raise ConflictError("That media server is not configured")
        return self._test_server.type

    @override
    def collection_providers(self) -> list[Any]:
        return [self._provider] if self._collections and self._provider else []

    @property
    @override
    def collections_supported(self) -> bool:
        return self._collections and self._provider is not None


class StaticImageClients(ProxyClientManager):
    """Return one caller-supplied client while recording requested URLs."""

    def __init__(self, client: Any | None = None) -> None:
        self.client = client if client is not None else object()
        self.requested_urls: list[str | None] = []

    @override
    async def get_client(self, url: str | None = None) -> httpx2.AsyncClient:
        self.requested_urls.append(url)
        return cast("httpx2.AsyncClient", self.client)

    @property
    def pooled_clients(self) -> int:
        return 1

    @override
    async def close(self) -> None:
        pass


class NoopDownloads(DownloadQueue):
    """A queue that accepts every job and runs none."""

    def __init__(self) -> None:
        pass

    @override
    async def snapshot_events(self) -> list[DownloadJobEvent]:
        return []

    @override
    async def queue_job(self, *_args: object, **_kwargs: object) -> QueuedJob:
        return QueuedJob("noop-job", created=True)

    @override
    async def committed(self, session: AsyncSession) -> None:
        return None

    @contextmanager
    @override
    def watch(self) -> Generator[DownloadWatch]:
        yield DownloadWatch()


class NoopDownloadRunner(DownloadRunner):
    """Download workers that never start."""

    def __init__(self) -> None:
        self.theme_handler = unused(DownloadThemeHandler)

    @property
    @override
    def healthy(self) -> bool:
        return True

    @override
    async def start(self) -> None:
        return None

    @override
    async def stop(self) -> None:
        return None


class NoopSchedules(NamedSchedules[Any, Any]):
    """Saved schedules that register nothing and run nothing."""

    def __init__(self, *, app_config: Settings) -> None:
        self.scheduler = SchedulerService(app_config=app_config)

    @property
    @override
    def healthy(self) -> bool:
        return True

    @override
    async def start(self) -> None:
        return None

    @override
    async def stop(self) -> None:
        return None


class NoopSync(SyncEngine):
    _running = False

    @property
    def running(self) -> bool:
        return self._running

    def __init__(self, *, app_config: Settings) -> None:
        self.job = ManagedBackgroundJob(
            JobKind.SYNC, NullEventPublisher(), database=unused(Database)
        )
        self.schedules = NoopSchedules(app_config=app_config)

    @override
    async def start(self) -> None:
        return None

    @override
    async def stop(self) -> None:
        self._running = False

    def request_stop(self) -> bool:
        running = self.running
        self._running = False
        return running

    @override
    def run_sync(self, body: SyncRunRequest) -> StatusResponse:
        started = not self.running
        self._running = True
        return StatusResponse.start(started=started)


class NoopBackgroundJobs(BackgroundJobRegistry):
    def __init__(self) -> None:
        super().__init__(NullEventPublisher(), database=unused(Database))

    @override
    def values(self) -> tuple[ManagedBackgroundJob, ...]:
        return ()

    @override
    async def stop(self) -> None:
        return None


class NoopAssets(AssetsService):
    """Assets runs whose saved schedules register nothing."""

    def __init__(self, *, app_config: Settings) -> None:
        self.schedules = NoopSchedules(app_config=app_config)


class NoopCatalog(CatalogService):
    def __init__(self, *, app_config: Settings) -> None:
        self.job = ManagedBackgroundJob(
            JobKind.CATALOG_SYNC, NullEventPublisher(), database=unused(Database)
        )
        self.scheduler = SchedulerService(app_config=app_config)
        self._running = False

    @override
    async def start(self) -> None:
        return None

    @override
    async def stop(self) -> None:
        return None

    @override
    async def get_status(self) -> CatalogStatus:
        return self._noop_status(enabled=False)

    @override
    async def set_enabled(self, *, enabled: bool) -> CatalogStatus:
        return self._noop_status(enabled=enabled)

    @staticmethod
    def _noop_status(*, enabled: bool) -> CatalogStatus:
        return CatalogStatus(
            enabled=enabled,
            repo_url="https://example.invalid/repo",
            catalog_url="https://example.invalid/catalog",
        )

    @override
    def start_background_sync(self) -> bool:
        if self._running:
            return False
        self._running = True
        return True


class NoopTmdb(TMDBClient):
    def __init__(self) -> None:
        pass

    @override
    async def test_connection(self) -> bool:
        return False

    @override
    async def art_candidates(
        self,
        media_type: MediaType | CatalogMediaType,
        tmdb_id: int,
        art_type: ArtType,
        *,
        season_num: int | None = None,
        language_filter: ArtLanguageFilter = ArtLanguageFilter.EN_NULL,
    ) -> list[ArtCandidate]:
        return []

    @override
    async def close(self) -> None:
        return None


class NoopYoutube(YouTubeResolver):
    def __init__(self) -> None:
        pass

    @override
    async def search(
        self,
        query: str = "",
        limit: int = 10,
        video_ids: Sequence[str] | None = None,
        *,
        wait: bool = True,
    ) -> list[ThemeSearchResult]:
        return []

    @override
    async def download_audio(
        self,
        youtube_id: str,
        min_duration: int = 30,
        max_duration: int = 300,
        progress_callback: Any = None,
        *,
        normalize_loudness: bool = False,
    ) -> ThemeAudio:
        raise NotImplementedError


def make_runtime(
    *,
    app_config: Settings,
    database: Database,
    scheduler: SchedulerService | None = None,
    config_dir: Path,
    connectivity_probe: Callable[
        [ProviderRegistry, TMDBClient], Awaitable[ConnectivityStatusResponse]
    ]
    | None = None,
    websockets: ConnectionManager | None = None,
    events: EventPublisher | None = None,
    background_jobs: BackgroundJobRegistry | None = None,
    provider_registry: ProviderRegistry | None = None,
    downloads: DownloadQueue | None = None,
    download_runner: DownloadRunner | None = None,
    sync: SyncEngine | None = None,
    backups: BackupService | None = None,
    assets: AssetsService | None = None,
    catalog: CatalogService | None = None,
    image_workers: ImageWorkers | None = None,
    asset_storage: AssetStorage | None = None,
    art_matcher: ArtMatcher | None = None,
    proxy_clients: ProxyClientManager | None = None,
    tmdb: TMDBClient | None = None,
    mediux: MediuxClient | None = None,
    youtube: YouTubeResolver | None = None,
    art: ArtService | None = None,
    library: LibraryService | None = None,
    audit: AuditService | None = None,
    collections: CollectionsService | None = None,
    themes: ThemesService | None = None,
    renamer: RenamerService | None = None,
    stats: StatsService | None = None,
) -> RuntimeServices:
    """Select typed collaborators before constructing the services that bind them."""
    scheduler = (
        SchedulerService(app_config=app_config) if scheduler is None else scheduler
    )
    connectivity_probe = (
        get_service_status if connectivity_probe is None else connectivity_probe
    )
    websockets = unused(ConnectionManager) if websockets is None else websockets
    events = NullEventPublisher() if events is None else events
    background_jobs = (
        BackgroundJobRegistry(events, database=database)
        if background_jobs is None
        else background_jobs
    )
    if provider_registry is None:
        provider_registry = attached_registry(app_config)
    downloads = NoopDownloads() if downloads is None else downloads
    download_runner = (
        NoopDownloadRunner() if download_runner is None else download_runner
    )
    sync = NoopSync(app_config=app_config) if sync is None else sync
    image_cache = ImageCache(
        image_cache_path(config_dir), uploads_path(config_dir), workers=ImageWorkers(1)
    )
    backups = (
        BackupService(
            scheduler=scheduler,
            publisher=events,
            store=BackupStore(
                database_path(config_dir),
                config_dir / "backups",
                timezone=app_config.tzinfo,
            ),
            image_cache=image_cache,
            app_config=app_config,
            database=database,
        )
        if backups is None
        else backups
    )
    assets = unused(AssetsService) if assets is None else assets
    catalog = NoopCatalog(app_config=app_config) if catalog is None else catalog
    image_workers = unused(ImageWorkers) if image_workers is None else image_workers
    asset_storage = (
        AssetStorage(app_config=app_config) if asset_storage is None else asset_storage
    )
    local_assets = LocalAssets(
        asset_storage=asset_storage,
        image_cache=image_cache,
        image_workers=image_workers,
        database=database,
        publisher=events,
    )
    art_matcher = unused(ArtMatcher) if art_matcher is None else art_matcher
    proxy_clients = (
        unused(ProxyClientManager) if proxy_clients is None else proxy_clients
    )
    tmdb = NoopTmdb() if tmdb is None else tmdb
    mediux = no_mediux() if mediux is None else mediux
    youtube = NoopYoutube() if youtube is None else youtube
    candidates = ArtCandidates(
        database=database,
        provider_registry=provider_registry,
        tmdb_client=tmdb,
        mediux=mediux,
        app_config=app_config,
    )

    remover = AssetRemover(
        asset_storage=asset_storage,
        provider_registry=provider_registry,
        database=database,
    )
    themes = (
        ThemesService(
            database=database,
            asset_storage=asset_storage,
            downloads=downloads,
            publisher=events,
            youtube_resolver=youtube,
            remover=remover,
        )
        if themes is None
        else themes
    )
    art = (
        art_service(
            app_config=app_config,
            database=database,
            asset_storage=asset_storage,
            matcher=art_matcher,
            image_workers=image_workers,
            downloads=downloads,
            publisher=events,
            provider_registry=provider_registry,
            candidates=candidates,
            image_clients=proxy_clients,
            image_cache=image_cache,
            remover=remover,
            local_assets=local_assets,
        )
        if art is None
        else art
    )
    library = (
        LibraryService(
            database=database,
            downloads=downloads,
            publisher=events,
            asset_storage=asset_storage,
            image_cache=image_cache,
            provider_registry=provider_registry,
            proxy_clients=proxy_clients,
            art=art,
            themes=themes,
            remover=remover,
        )
        if library is None
        else library
    )
    audit = (
        AuditService(
            background_jobs=background_jobs,
            provider_registry=provider_registry,
            local_assets=local_assets,
            image_workers=image_workers,
            publisher=events,
            database=database,
            collection_art=art.collections,
            server_copies=make_server_copies(
                app_config=app_config,
                image_clients=proxy_clients,
                config_dir=config_dir,
                image_workers=image_workers,
            ),
            theme_handler=download_runner.theme_handler,
            app_config=app_config,
        )
        if audit is None
        else audit
    )
    needs = AssetNeeds(database=database, provider_registry=provider_registry)
    collections = (
        CollectionsService(
            needs=needs,
            tmdb=tmdb,
            mdblist=MDBListClient(app_config=app_config),
            art=art.collections,
            remover=remover,
            database=database,
            provider_registry=provider_registry,
            publisher=events,
            downloads=downloads,
            asset_locks=asset_storage.asset_locks,
            proxy_clients=proxy_clients,
            app_config=app_config,
        )
        if collections is None
        else collections
    )
    renamer = (
        RenamerService(
            background_jobs=background_jobs,
            publisher=events,
            app_config=app_config,
            local_assets=local_assets,
            provider_registry=provider_registry,
            database=database,
        )
        if renamer is None
        else renamer
    )
    stats = (
        StatsService(
            database=database,
            backups=backups,
            image_cache=image_cache,
            collections=collections.reader,
        )
        if stats is None
        else stats
    )

    notifier = RunNotifier(app_config=app_config, database=database)
    tmdb_items = TmdbItemsService(
        app_config=app_config,
        database=database,
        tmdb_client=tmdb,
        art=art,
        themes=themes,
        downloads=downloads,
        asset_locks=asset_storage.asset_locks,
        publisher=events,
        catalog=CatalogBrowser(database=database),
    )
    return RuntimeServices(
        notifier=notifier,
        notifications=NotificationSettings(database=database, notifier=notifier),
        app_settings=app_config,
        database=database,
        auth=AuthService(app_config, database),
        redactor=Redactor(app_config.secret_values()),
        scheduler=scheduler,
        websockets=websockets,
        events=events,
        background_jobs=background_jobs,
        provider_registry=provider_registry,
        downloads=downloads,
        download_runner=download_runner,
        sync=sync,
        backups=backups,
        assets=assets,
        catalog=catalog,
        image_workers=image_workers,
        asset_storage=asset_storage,
        art_matcher=art_matcher,
        proxy_clients=proxy_clients,
        tmdb=tmdb,
        mediux=mediux,
        youtube=youtube,
        art=art,
        art_sets=ArtSets(
            database=database, mediux=mediux, art=art, tmdb_items=tmdb_items
        ),
        remover=remover,
        library=library,
        audit=audit,
        collections=collections,
        themes=themes,
        tmdb_items=tmdb_items,
        renamer=renamer,
        stats=stats,
        needs=needs,
        config_dir=config_dir,
        connectivity_probe=connectivity_probe,
    )


class RecordingPublisher(NullEventPublisher):
    """Event publisher that records everything a managed job broadcasts."""

    def __init__(self) -> None:
        self.events: list[tuple[str, Any]] = []
        self._published = asyncio.Condition()

    @override
    async def broadcast(
        self,
        event: str,
        payload: Any = None,
        *,
        before_publish: Callable[[], None] | None = None,
    ) -> None:
        """Record one broadcast as the hub sends it, after its projection updates."""
        await super().broadcast(event, payload, before_publish=before_publish)
        async with self._published:
            self.events.append((event, validate_event_payload(event, payload)))
            self._published.notify_all()

    @override
    async def broadcast_built(
        self,
        builder: Callable[[], tuple[str, Any] | None],
    ) -> None:
        """Record the event the builder makes, as the hub would send it."""
        if (built := builder()) is not None:
            await self.broadcast(*built)

    async def wait_until(self, condition: Callable[[], Awaitable[bool]]) -> None:
        """Wait, one broadcast at a time, until *condition* holds.

        Services announce every state change, so a state the test waits for
        is reached on a broadcast rather than after some amount of time.
        """
        while True:
            seen = len(self.events)
            if await condition():
                return
            async with self._published:
                while len(self.events) == seen:
                    await self._published.wait()

    def names(self) -> list[str]:
        """Return just the event names, in order."""
        return [event for event, _ in self.events]

    def payloads(self, event: str) -> list[Any]:
        """Return the payloads broadcast for one event name."""
        return [payload for name, payload in self.events if name == event]


def scan_issue(current: str, suggested: str) -> AssetIssue:
    """Return a scan finding that suggests renaming *current* to *suggested*."""
    return AssetIssue(
        folder=str(Path(current).parent),
        current_path=current,
        current_filename=Path(current).name,
        suggested_path=suggested,
        suggested_filename=Path(suggested).name,
        type=ServerAsset.POSTER,
        width=1000,
        height=1500,
        conflict=False,
        potential_false_positive=False,
    )


#: When a test's job finished, as events and stored results write it.
FINISHED_TEXT = "2026-01-01T01:00:00Z"
#: The same moment, which a result's key names.
FINISHED = datetime.fromisoformat(FINISHED_TEXT)
#: A moment before FINISHED, naming a result that is no longer current.
EARLIER = datetime(2025, 12, 31, tzinfo=UTC)


def job_payload(event: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Return *payload* with what every event of a run names, for the event *event*."""
    prefix, status = event.rsplit(".", 1)
    [kind] = [kind for kind in JobKind if kind.event_prefix == prefix]
    return {
        "run_id": f"{kind}-run",
        "started_at": EARLIER,
        **payload,
        "job": {"kind": kind, "status": status, **payload.get("job", {})},
    }


def job_event(event: str, payload: dict[str, Any]) -> JobEnvelope:
    """Return *payload* as the model of the job event *event*."""
    return event_model(event, job_payload(event, payload), JobEnvelope)


async def finish_run(
    job: ManagedBackgroundJob, database: Database, *findings: StrictBaseModel
) -> None:
    """Leave *findings* as the result of a run of *job* that ended at FINISHED."""
    event = f"{job.kind.event_prefix}.{LifecycleStatus.COMPLETED}"
    ended = job_event(
        event,
        {
            "run_id": uuid4().hex,
            "finished_at": FINISHED,
            "results_total": len(findings),
        },
    )
    await job_results.persist(database, event, ended, results=findings)
    job.remember(event, ended)


async def run_findings(
    job: ManagedBackgroundJob, database: Database
) -> list[dict[str, Any]]:
    """Return the stored findings of the finished run *job* shows."""
    assert job.final_snapshot is not None
    run_id = job.final_snapshot.payload.run_id
    return (await job_results.results(database, run_id)).items


class JobProbe:
    """A real JobContext plus the events and snapshots it produced.

    Managed jobs decide their own terminal status and snapshot behaviour, so
    tests observe them through a genuine context rather than a stand-in.
    """

    def __init__(
        self, kind: JobKind, database: Database, *, stop_requested: bool = False
    ) -> None:
        self.publisher = RecordingPublisher()
        self.snapshots: list[JobSnapshot] = []
        self.resume_snapshots: list[JobSnapshot] = []
        self.context = JobContext(
            persistence=JobPersistence(database, kind),
            publisher=self.publisher,
            remember=self._remember,
        )
        if stop_requested:
            self.request_stop()

    def request_stop(self) -> None:
        """Ask the job to stop, as the slot does when a client stops it."""
        self.context.stop_event.set()

    def _remember(self, event: str, payload: JobEnvelope) -> None:
        """Record a snapshot, of the run's end or of where it stands."""
        ended = payload.job.status.terminal
        snapshots = self.snapshots if ended else self.resume_snapshots
        snapshots.append(JobSnapshot(event, payload))

    @property
    def events(self) -> list[tuple[str, Any]]:
        """Every broadcast event."""
        return self.publisher.events

    def names(self) -> list[str]:
        """Return just the broadcast event names, in order."""
        return self.publisher.names()

    def terminal(self) -> JobSnapshot:
        """Return the single terminal snapshot, failing if there is not exactly one."""
        assert len(self.snapshots) == 1, self.snapshots
        return self.snapshots[0]


TEMP_IMAGE_CACHES: list[Path] = []


def make_image_cache(app_config: Settings | None = None) -> ImageCache:
    """Build an isolated image cache for a service test."""
    del app_config
    root = Path(mkdtemp(prefix="overture-image-cache-"))
    TEMP_IMAGE_CACHES.append(root)
    return ImageCache(root / "cache", root / "uploads", workers=ImageWorkers(1))


class Downloads(NamedTuple):
    """A real download queue and the runner that works it."""

    queue: DownloadQueue
    runner: DownloadRunner


def make_downloads(
    publisher: EventPublisher,
    *,
    provider_registry: ProviderRegistry,
    asset_storage: AssetStorage,
    image_workers: ImageWorkers,
    image_clients: ProxyClientManager,
    youtube_resolver: YouTubeResolver,
    app_config: Settings,
    database: Database,
    image_cache: ImageCache | None = None,
    collection_art: CollectionArtService | None = None,
) -> Downloads:
    """Wire a real download queue and runner with the test's external collaborators."""
    events = DownloadEventPublisher(publisher)
    queue = DownloadQueue(events=events, database=database)
    runner = DownloadRunner(
        queue=queue,
        collection_art=collection_art or unused(CollectionArtService),
        art_handler=DownloadArtHandler(
            provider_registry=provider_registry,
            asset_storage=asset_storage,
            image_cache=image_cache or make_image_cache(app_config),
            image_workers=image_workers,
            image_clients=image_clients,
            app_config=app_config,
            database=database,
        ),
        theme_handler=DownloadThemeHandler(
            asset_storage=asset_storage,
            youtube_resolver=youtube_resolver,
            database=database,
        ),
        provider_registry=provider_registry,
        events=events,
        publisher=publisher,
        asset_locks=asset_storage.asset_locks,
        app_config=app_config,
        database=database,
    )
    return Downloads(queue, runner)


def quiet_candidates(
    *, app_config: Settings, database: Database, mediux: MediuxClient | None = None
) -> ArtCandidates:
    """Candidates for a run: no service offers any but *mediux*."""
    return ArtCandidates(
        database=database,
        provider_registry=NoopProviderRegistry(),
        tmdb_client=unused(TMDBClient),
        mediux=mediux or no_mediux(),
        app_config=app_config,
    )


def make_local_assets(
    *,
    app_config: Settings,
    database: Database,
    image_workers: ImageWorkers | None = None,
    asset_storage: AssetStorage | None = None,
    image_cache: ImageCache | None = None,
    publisher: EventPublisher | None = None,
) -> LocalAssets:
    """Build the local-file record service the way the runtime does."""
    return LocalAssets(
        asset_storage=asset_storage or AssetStorage(app_config=app_config),
        image_cache=image_cache or make_image_cache(app_config),
        image_workers=image_workers or ImageWorkers(app_config.IMAGE_WORKERS),
        database=database,
        publisher=publisher or NullEventPublisher(),
    )


class RecordingSchedules(NoopSchedules):
    def __init__(self, *, app_config: Settings) -> None:
        super().__init__(app_config=app_config)
        self.calls: list[tuple[str, object]] = []

    @override
    async def all(self) -> list[Any]:
        self.calls.append(("list", None))
        return []

    @override
    async def create(self, fields: ScheduleWrite[Any]) -> Any:
        self.calls.append(("create", (fields.name, fields.config)))
        return 1

    @override
    async def update(self, schedule_id: int, fields: ScheduleWrite[Any]) -> Any:
        self.calls.append(("update", (schedule_id, fields.name, fields.config)))
        return schedule_id

    @override
    async def delete(self, schedule_id: int) -> StatusResponse:
        self.calls.append(("delete", schedule_id))
        return StatusResponse(status=Status.DELETED)

    @override
    async def run_now(self, schedule_id: int) -> StatusResponse:
        self.calls.append(("run", schedule_id))
        return StatusResponse(status=Status.QUEUED)


class NoTmdbFacts(TmdbEnrichment):
    """TMDB enrichment for runs whose tests are not about TMDB facts."""

    def __init__(self) -> None:
        pass

    @override
    async def run(self, *_args: object, **_kwargs: object) -> int:
        return 0

    @override
    async def read_new(self, item_ids: list[int]) -> int:
        return 0


def server_sections(items: Iterable[ServerItem]) -> list[ServerSection]:
    """The libraries a fake server lists: those its items are filed under."""
    return [
        ServerSection(
            library_id.partition(":")[2], library_id, media_type, library_id=library_id
        )
        for library_id, media_type in dict.fromkeys(
            (item.library_id, item.media_type) for item in items if item.library_id
        )
    ]


def make_remover(
    provider: Any, *, app_config: Settings, database: Database
) -> AssetRemover:
    """An asset remover for *provider*, deleting files beneath real folders."""
    return AssetRemover(
        asset_storage=AssetStorage(app_config=app_config),
        provider_registry=NoopProviderRegistry(provider),
        database=database,
    )
