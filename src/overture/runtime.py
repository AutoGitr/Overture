"""Application runtime service container."""

lazy import asyncio
lazy import faulthandler
lazy import inspect
lazy import logging
lazy import os
lazy import sys
lazy from collections.abc import Awaitable, Callable
lazy from dataclasses import dataclass, field
lazy from pathlib import Path

lazy from sqlalchemy.exc import SQLAlchemyError
lazy from sqlmodel import text

lazy from overture.config import MediaServerConfig, Settings, load_configuration
lazy from overture.db.session import Database
lazy from overture.domain import JobKind, MediaServerState
lazy from overture.integrations.mdblist import MDBListClient
lazy from overture.integrations.mediux import MediuxClient
lazy from overture.integrations.proxy import ProxyClientManager
lazy from overture.integrations.tmdb import TMDBClient
lazy from overture.jobs.registry import BackgroundJobRegistry
lazy from overture.jobs.results import interrupt_unfinished, latest_runs
lazy from overture.jobs.slot import ManagedBackgroundJob
lazy from overture.media_servers.health import MediaServerHealth
lazy from overture.media_servers.registry import ProviderRegistry
lazy from overture.runtime_paths import (
    database_path,
    database_url,
    image_cache_path,
    uploads_path,
)
lazy from overture.schemas.common import JobEnvelope
lazy from overture.schemas.settings import ConnectivityStatusResponse
lazy from overture.services.art.candidates import ArtCandidates
lazy from overture.services.art.choice import ArtSelector
lazy from overture.services.art.collection_art import CollectionArtService
lazy from overture.services.art.matcher import ArtMatcher
lazy from overture.services.art.service import ArtService
lazy from overture.services.art_sets import ArtSets
lazy from overture.services.assets import AssetsService
lazy from overture.services.audit.service import AuditService
lazy from overture.services.auth.service import AuthService
lazy from overture.services.backup.events import BackupEvents
lazy from overture.services.backup.files import BackupStore
lazy from overture.services.backup.service import BackupService
lazy from overture.services.catalog.service import CatalogService
lazy from overture.services.collections.service import CollectionsService
lazy from overture.services.downloads.art import DownloadArtHandler
lazy from overture.services.downloads.events import DownloadEventPublisher
lazy from overture.services.downloads.queue import DownloadQueue
lazy from overture.services.downloads.runner import DownloadRunner
lazy from overture.services.downloads.theme import DownloadThemeHandler
lazy from overture.services.downloads.youtube import (
    YouTubeResolver,
    theme_runtime_available,
)
lazy from overture.services.health import get_service_status
lazy from overture.services.image_workers import ImageWorkers
lazy from overture.services.job_snapshots import JobSnapshots
lazy from overture.services.library import LibraryService
lazy from overture.services.local_assets.service import LocalAssets
lazy from overture.services.needs import AssetNeeds
lazy from overture.services.notifications import (
    NotificationSettings,
    NotifyingPublisher,
    RunNotifier,
)
lazy from overture.services.realtime import RealtimeSnapshotBuilder, media_server_status
lazy from overture.services.removal import AssetRemover
lazy from overture.services.renamer.service import RenamerService
lazy from overture.services.schedules.scheduler import SchedulerService
lazy from overture.services.servers.copies import ServerCopies
lazy from overture.services.servers.listing import ServerListing
lazy from overture.services.servers.roster import MediaServerRoster
lazy from overture.services.settings import SettingsService
lazy from overture.services.stats import StatsService
lazy from overture.services.storage.assets import AssetStorage
lazy from overture.services.storage.image_cache import ImageCache
lazy from overture.services.storage.uploads import ArtUploads
lazy from overture.services.sync.engine import SyncEngine
lazy from overture.services.themes import ThemesService
lazy from overture.services.tmdb_items import TmdbItemsService
lazy from overture.utils.file import process_owner
lazy from overture.utils.security import Redactor
lazy from overture.utils.temporary import clean_abandoned_operations
lazy from overture.utils.threads import owned_thread
lazy from overture.version import APP_VERSION
lazy from overture.ws.connection_manager import ConnectionManager
lazy from overture.ws.emitter import WebSocketEventEmitter
lazy from overture.ws.events import EventPublisher, event_model

logger = logging.getLogger(__name__)

type LifecycleOperation = Callable[[], Awaitable[None] | None]


#: Seconds the runtime's own teardown may take before shutdown reports it stuck.
SHUTDOWN_TIMEOUT = 30


@dataclass(slots=True, frozen=True)
class LifecycleService:
    """One runtime service and the operations that own its lifetime."""

    name: str
    start: LifecycleOperation
    stop: LifecycleOperation


@dataclass(slots=True)
class RuntimeServices:
    """Own long-lived services and their startup/shutdown order.

    This holds *what services exist*; :func:`build_runtime` holds *how the
    production ones are wired*. Tests construct this directly with fakes
    instead of threading overrides through a constructor.
    """

    app_settings: Settings
    database: Database
    auth: AuthService
    redactor: Redactor
    scheduler: SchedulerService
    websockets: ConnectionManager
    events: EventPublisher
    background_jobs: BackgroundJobRegistry
    image_workers: ImageWorkers
    asset_storage: AssetStorage
    tmdb: TMDBClient
    mediux: MediuxClient
    youtube: YouTubeResolver
    provider_registry: ProviderRegistry
    art_matcher: ArtMatcher
    proxy_clients: ProxyClientManager
    downloads: DownloadQueue
    download_runner: DownloadRunner
    sync: SyncEngine
    backups: BackupService
    assets: AssetsService
    catalog: CatalogService
    #: Keeps assets' needs and collections' places in step with their inputs.
    needs: AssetNeeds
    art: ArtService
    art_sets: ArtSets
    remover: AssetRemover
    library: LibraryService
    audit: AuditService
    collections: CollectionsService
    themes: ThemesService
    tmdb_items: TmdbItemsService
    renamer: RenamerService
    stats: StatsService
    notifier: RunNotifier
    notifications: NotificationSettings
    config_dir: Path
    connectivity_probe: Callable[
        [ProviderRegistry, TMDBClient], Awaitable[ConnectivityStatusResponse]
    ] = get_service_status

    _ping_task: asyncio.Task[None] | None = field(default=None, init=False)
    _connectivity_task: asyncio.Task[None] | None = field(default=None, init=False)
    _started: set[str] = field(default_factory=set[str], init=False)
    _shutdown_task: asyncio.Task[None] | None = field(default=None, init=False)
    _shutdown_errors: list[str] = field(default_factory=list[str], init=False)
    _announcements: set[asyncio.Task[None]] = field(
        default_factory=set[asyncio.Task[None]], init=False
    )
    #: The shutdown step under way, which a teardown that overruns names.
    _stopping: str | None = field(default=None, init=False)

    @property
    def job_slots(self) -> dict[JobKind, ManagedBackgroundJob]:
        """Every job slot, by the kind of job it runs."""
        slots = [
            self.sync.job,
            *self.background_jobs.values(),
            self.catalog.job,
            self.backups.events.job,
        ]
        return {slot.lifecycle.kind: slot for slot in slots}

    def server_listing(self) -> ServerListing:
        """Return what the media servers offer: their libraries and web links."""
        return ServerListing(self.provider_registry)

    def settings_service(self) -> SettingsService:
        """Return the application settings service over the live services."""
        return SettingsService(
            database=self.database,
            app_config=self.app_settings,
            provider_registry=self.provider_registry,
            needs=self.needs,
            tmdb=self.tmdb,
        )

    def job_snapshots(self) -> JobSnapshots:
        """Return what clients read and clear of the job slots' runs."""
        return JobSnapshots(job_slots=self.job_slots, database=self.database)

    def realtime_snapshot(self) -> RealtimeSnapshotBuilder:
        """Return a builder of one realtime snapshot from the live services."""
        return RealtimeSnapshotBuilder(
            jobs=tuple(self.job_slots.values()),
            provider_registry=self.provider_registry,
            app_version=APP_VERSION,
            timezone=self.app_settings.TZ,
            downloads=self.downloads,
            catalog=self.catalog,
        )

    def _lifecycle(self) -> tuple[LifecycleService, ...]:
        """Return services in dependency-safe startup order."""
        return (
            LifecycleService(
                "downloads", self.download_runner.start, self.download_runner.stop
            ),
            LifecycleService("sync", self.sync.start, self.sync.stop),
            LifecycleService("backups", self.backups.start, self.backups.stop),
            LifecycleService(
                "asset schedules",
                self.assets.start,
                self.assets.stop,
            ),
            LifecycleService(
                "catalog",
                self.catalog.start,
                self.catalog.stop,
            ),
            LifecycleService("scheduler", self.scheduler.start, self.scheduler.stop),
        )

    async def start(self) -> None:
        """Start runtime services in dependency order."""
        config = self.app_settings
        logger.info(
            "Overture %s starting (Python %s, %s, timezone %s)",
            APP_VERSION,
            sys.version.split()[0],
            process_owner(),
            config.TZ,
        )
        if not config.MEDIA_SERVERS:
            logger.info("Media server: none; running on OvertureDB and TMDB")
        for server in config.MEDIA_SERVERS:
            logger.info(
                "Media server %s: %s at %s",
                server.title,
                server.type.display_name,
                server.url,
            )
            for setting, folder in server.local_folders():
                if not folder.is_dir():
                    logger.warning(
                        "%s names %s, which is not a folder here; check the mount",
                        setting,
                        folder,
                    )
        logger.info(
            "App URL: %s",
            config.APP_URL or "not set; using the request host and HTTP cookies",
        )
        if config.AUTH_MODE == "none":
            logger.warning(
                "Running with AUTH_MODE=none disables all authentication and leaves "
                "your instance open to anyone who can reach its port. Never expose an "
                "unprotected instance to the internet."
            )
        self._ensure_config_dir()

        await owned_thread(clean_abandoned_operations, self.config_dir)
        faulthandler.enable()
        await self.database.initialize(self.backups.backup_before_upgrade)
        await MediaServerRoster(
            database=self.database, provider_registry=self.provider_registry
        ).reconcile()
        await self.needs.apply_all()
        await interrupt_unfinished(self.database)
        runs = await latest_runs(self.database)
        for kind, job in self.job_slots.items():
            if latest := runs.get(kind):
                job.save_snapshot(
                    latest.event,
                    event_model(latest.event, latest.summary, JobEnvelope),
                )

        for service in self._lifecycle():
            self._started.add(service.name)
            result = service.start()
            if inspect.isawaitable(result):
                await result
        self.provider_registry.listen(self._announce_media_server)
        self._ping_task = asyncio.create_task(self.websockets.start_ping_loop())
        self._connectivity_task = asyncio.create_task(self._log_connectivity())
        self._ping_task.add_done_callback(self._observe_task)
        self._connectivity_task.add_done_callback(self._observe_task)

        logger.info("Overture ready on port %d", config.OVERTURE_PORT)

    async def stop(self) -> None:
        """Allow ``SHUTDOWN_TIMEOUT`` for owned teardown, reporting unfinished work."""
        if self._shutdown_task is None:
            self._shutdown_task = asyncio.create_task(self._stop())
            self._shutdown_task.add_done_callback(self._observe_task)
        completed, _ = await asyncio.wait(
            {self._shutdown_task}, timeout=SHUTDOWN_TIMEOUT
        )
        if not completed:
            logger.error(
                "Shutdown exceeded %d seconds; still stopping: %s",
                SHUTDOWN_TIMEOUT,
                ", ".join(sorted({*self._started, self._stopping or "the runtime"})),
            )
            raise TimeoutError("Application teardown incomplete")
        self._shutdown_task.result()

    def _announce_media_server(
        self, server: MediaServerConfig, health: MediaServerHealth
    ) -> None:
        """Tell clients a media server went down or came back."""
        # Shutting down closes the sockets a broadcast would reach.
        if self._shutdown_task is not None:
            return
        server_id = next(
            provider.server_id
            for provider in self.provider_registry.providers()
            if provider.server.key == server.key
        )
        task = asyncio.create_task(
            self.events.broadcast(
                "media-server.status",
                media_server_status(server_id, server.title, health).model_dump(
                    mode="json"
                ),
            )
        )
        self._announcements.add(task)
        task.add_done_callback(self._announcements.discard)
        task.add_done_callback(self._observe_task)

    @staticmethod
    def _observe_task(task: asyncio.Task[None]) -> None:
        if not task.cancelled() and (failure := task.exception()) is not None:
            logger.error("Runtime task failed: %s", task.get_name(), exc_info=failure)

    async def _stop(self) -> None:
        """Stop runtime services in reverse dependency order."""
        logger.info("Overture shutting down")
        await self._cancel_background_task("websocket ping", self._ping_task)
        self._ping_task = None
        await self._cancel_background_task(
            "connectivity check", self._connectivity_task
        )
        self._connectivity_task = None
        for announcement in list(self._announcements):
            await self._cancel_background_task(
                "media server announcement", announcement
            )
        await self._shutdown_step("scheduler", self.scheduler.stop)
        self._started.discard("scheduler")
        await self._shutdown_step("background jobs", self.background_jobs.stop)
        for service in reversed(self._lifecycle()):
            if service.name in self._started:
                await self._shutdown_step(service.name, service.stop)
                self._started.discard(service.name)
        await self._shutdown_step("collection sources", self.collections.close)
        await self._shutdown_step("notifications", self.notifier.close)
        await self._shutdown_step("websockets", self.websockets.close)
        await self._shutdown_step("authentication", self.auth.close)
        await self._shutdown_step("art matcher", self.art_matcher.close)
        await self._shutdown_step("provider registry", self.provider_registry.close)
        await self._shutdown_step("proxy clients", self.proxy_clients.close)
        await self._shutdown_step("tmdb client", self.tmdb.close)
        await self._shutdown_step("Mediux client", self.mediux.close)
        await self._shutdown_step("image workers", self.image_workers.close)
        await self._shutdown_step("library", self.library.close)
        await self._shutdown_step("database engine", self.database.close)
        self._started.clear()
        if self._shutdown_errors:
            logger.error(
                "Overture stopped, but these failed to stop: %s",
                ", ".join(self._shutdown_errors),
            )
            raise RuntimeError("Application teardown failed")
        logger.info("Overture stopped")

    async def _cancel_background_task(
        self,
        name: str,
        task: asyncio.Task[None] | None,
    ) -> None:
        """Cancel one runtime-owned task and log unexpected shutdown failures."""
        if task is None:
            return
        self._stopping = name
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            return
        except Exception:
            self._shutdown_errors.append(name)
            logger.exception("The %s task failed during shutdown", name)

    async def _shutdown_step(
        self,
        name: str,
        operation: Callable[[], Awaitable[None] | None],
    ) -> None:
        """Run one shutdown operation while preserving visibility into failures."""
        self._stopping = name
        try:
            result = operation()
            if inspect.isawaitable(result):
                await result
        except Exception:
            self._shutdown_errors.append(name)
            logger.exception("Stopping the %s failed", name)

    async def readiness_checks(self) -> dict[str, bool]:
        """Return dependency readiness checks for authenticated traffic."""
        checks = {
            "config": True,
            "database": False,
            "theme_runtime": theme_runtime_available(),
            "downloads": self.download_runner.healthy,
            "image_workers": self.image_workers.healthy,
            "asset_schedules": self.assets.healthy,
            "sync_schedules": self.sync.schedules.healthy,
            "scheduler": self.scheduler.running,
            "websocket_ping": self._ping_task is not None
            and not self._ping_task.done(),
        }

        try:
            async with asyncio.timeout(2):
                async with self.database.engine.connect() as conn:
                    await conn.execute(text("SELECT 1"))
            checks["database"] = True
        except (SQLAlchemyError, OSError) as exc:
            logger.warning("Readiness check could not reach the database: %s", exc)
        return checks

    def _ensure_config_dir(self) -> None:
        """Create and validate the persistent config directory."""
        try:
            self.config_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise RuntimeError(
                f"Could not create persistent config directory {self.config_dir}"
            ) from exc
        if not self.config_dir.is_dir() or not os.access(self.config_dir, os.W_OK):
            raise RuntimeError(
                f"Persistent config directory {self.config_dir} is not writable "
                f"by {process_owner()}"
            )

    async def _log_connectivity(self) -> None:
        """Report once, after startup, which external services answer."""
        config = self.app_settings
        status = await self.connectivity_probe(self.provider_registry, self.tmdb)
        # Without a media server, its health stays unknown and no notice shows.
        services = {
            provider.server.title: (
                provider.health.current.state is MediaServerState.REACHABLE,
                (
                    f"{provider.server.variable('url')} and "
                    f"{provider.server.variable('api_key')}"
                ),
            )
            for provider in self.provider_registry.providers()
        }
        if config.tmdb_configured:
            services["TMDB"] = (status.tmdb, "TMDB_READ_ACCESS_TOKEN")
        for name, (reachable, settings) in services.items():
            if reachable:
                logger.info("Connected to %s", name)
            else:
                logger.warning("%s is not reachable; check %s", name, settings)


def build_runtime(
    *,
    app_settings: Settings | None = None,
    database: Database | None = None,
    config_dir: Path | None = None,
) -> RuntimeServices:
    """Construct the production runtime with its real service wiring."""
    app_config = (
        app_settings if app_settings is not None else load_configuration(Settings)
    )
    config_dir = (
        config_dir if config_dir is not None else app_config.OVERTURE_CONFIG_DIR
    )
    database = database if database is not None else Database(database_url(config_dir))
    # A local names a service more than one other takes; a service only the
    # runtime holds is built where it is handed over.

    # Infrastructure: events, storage, images and the clients of outside services.
    websockets = ConnectionManager()
    notifier = RunNotifier(app_config=app_config, database=database)
    events: EventPublisher = NotifyingPublisher(
        WebSocketEventEmitter(websockets), notifier
    )
    image_workers = ImageWorkers(app_config.IMAGE_WORKERS)
    asset_storage = AssetStorage(app_config=app_config)
    image_cache = ImageCache(
        image_cache_path(config_dir), uploads_path(config_dir), workers=image_workers
    )
    local_assets = LocalAssets(
        asset_storage=asset_storage,
        image_workers=image_workers,
        image_cache=image_cache,
        database=database,
        publisher=events,
    )
    tmdb = TMDBClient(app_config=app_config)
    mediux = MediuxClient(app_version=APP_VERSION)
    youtube = YouTubeResolver(
        config_dir,
        download_workers=app_config.THEME_DOWNLOAD_WORKERS,
        cookies_file=app_config.youtube_cookies_file,
    )
    proxy_clients = ProxyClientManager(app_config=app_config)
    provider_registry = ProviderRegistry(app_config=app_config)
    background_jobs = BackgroundJobRegistry(events, database=database)
    scheduler = SchedulerService(app_config=app_config)

    # Art primitives: finding, choosing, storing and removing artwork.
    candidates = ArtCandidates(
        database=database,
        provider_registry=provider_registry,
        tmdb_client=tmdb,
        mediux=mediux,
        app_config=app_config,
    )
    art_matcher = ArtMatcher(
        app_config=app_config,
        database=database,
        image_workers=image_workers,
        local_assets=local_assets,
        provider_registry=provider_registry,
        candidates=candidates,
        image_clients=proxy_clients,
        # Twice the image workers keeps the process pool fed while one batch is
        # still downloading, without flooding the image hosts.
        compare_concurrency=max(2, app_config.IMAGE_WORKERS * 2),
    )
    remover = AssetRemover(
        asset_storage=asset_storage,
        provider_registry=provider_registry,
        database=database,
    )
    art_uploads = ArtUploads(image_cache=image_cache, image_workers=image_workers)
    server_copies = ServerCopies(
        image_workers=image_workers,
        image_clients=proxy_clients,
        uploads=art_uploads,
        config_dir=config_dir,
    )
    art_selector = ArtSelector(
        app_config=app_config,
        database=database,
        provider_registry=provider_registry,
        image_clients=proxy_clients,
        uploads=art_uploads,
    )
    collection_art = CollectionArtService(
        app_config=app_config,
        database=database,
        asset_locks=asset_storage.asset_locks,
        matcher=art_matcher,
        image_workers=image_workers,
        publisher=events,
        provider_registry=provider_registry,
        candidates=candidates,
        image_clients=proxy_clients,
        image_cache=image_cache,
        selector=art_selector,
        uploads=art_uploads,
        remover=remover,
        server_copies=server_copies,
    )

    # Feature services.
    download_events = DownloadEventPublisher(events)
    downloads = DownloadQueue(events=download_events, database=database)
    download_themes = DownloadThemeHandler(
        asset_storage=asset_storage,
        youtube_resolver=youtube,
        database=database,
    )
    download_runner = DownloadRunner(
        queue=downloads,
        art_handler=DownloadArtHandler(
            provider_registry=provider_registry,
            asset_storage=asset_storage,
            image_cache=image_cache,
            image_workers=image_workers,
            image_clients=proxy_clients,
            app_config=app_config,
            database=database,
        ),
        collection_art=collection_art,
        theme_handler=download_themes,
        provider_registry=provider_registry,
        events=download_events,
        publisher=events,
        asset_locks=asset_storage.asset_locks,
        app_config=app_config,
        database=database,
    )
    backups = BackupService(
        scheduler=scheduler,
        events=BackupEvents(events),
        store=BackupStore(
            database_path(config_dir),
            config_dir / "backups",
            timezone=app_config.tzinfo,
        ),
        image_cache=image_cache,
        app_config=app_config,
        database=database,
    )
    themes = ThemesService(
        database=database,
        asset_storage=asset_storage,
        downloads=downloads,
        publisher=events,
        youtube_resolver=youtube,
        remover=remover,
    )
    art = ArtService(
        database=database,
        asset_storage=asset_storage,
        matcher=art_matcher,
        downloads=downloads,
        publisher=events,
        candidates=candidates,
        uploads=art_uploads,
        selector=art_selector,
        collections=collection_art,
        remover=remover,
        local_assets=local_assets,
    )
    needs = AssetNeeds(database=database, provider_registry=provider_registry)
    collections = CollectionsService(
        needs=needs,
        tmdb=tmdb,
        mdblist=MDBListClient(app_config=app_config),
        art=collection_art,
        remover=remover,
        database=database,
        provider_registry=provider_registry,
        publisher=events,
        downloads=downloads,
        asset_locks=asset_storage.asset_locks,
        proxy_clients=proxy_clients,
        app_config=app_config,
    )
    catalog = CatalogService(
        scheduler=scheduler,
        publisher=events,
        app_config=app_config,
        database=database,
        config_dir=config_dir,
        needs=needs,
        app_version=APP_VERSION,
    )

    tmdb_items = TmdbItemsService(
        app_config=app_config,
        database=database,
        tmdb_client=tmdb,
        art=art,
        themes=themes,
        downloads=downloads,
        asset_locks=asset_storage.asset_locks,
        publisher=events,
        catalog=catalog.browser,
    )
    return RuntimeServices(
        notifier=notifier,
        notifications=NotificationSettings(database=database, notifier=notifier),
        app_settings=app_config,
        database=database,
        auth=AuthService(app_config, database),
        redactor=Redactor(app_config.secret_values()),
        config_dir=config_dir,
        scheduler=scheduler,
        websockets=websockets,
        events=events,
        background_jobs=background_jobs,
        image_workers=image_workers,
        asset_storage=asset_storage,
        tmdb=tmdb,
        mediux=mediux,
        youtube=youtube,
        provider_registry=provider_registry,
        art_matcher=art_matcher,
        proxy_clients=proxy_clients,
        downloads=downloads,
        download_runner=download_runner,
        sync=SyncEngine(
            tmdb_client=tmdb,
            library_gate=background_jobs.library_gate,
            app_config=app_config,
            database=database,
            downloads=downloads,
            asset_locks=asset_storage.asset_locks,
            provider_registry=provider_registry,
            scheduler=scheduler,
            publisher=events,
            local_assets=local_assets,
            config_dir=config_dir,
            groups=collections.groups,
            server_copies=server_copies,
        ),
        backups=backups,
        assets=AssetsService(
            background_jobs=background_jobs,
            downloads=downloads,
            asset_locks=asset_storage.asset_locks,
            provider_registry=provider_registry,
            art_matcher=art_matcher,
            art=collection_art,
            candidates=candidates,
            youtube_resolver=youtube,
            scheduler=scheduler,
            publisher=events,
            app_config=app_config,
            local_assets=local_assets,
            database=database,
        ),
        catalog=catalog,
        art=art,
        art_sets=ArtSets(
            database=database, mediux=mediux, art=art, tmdb_items=tmdb_items
        ),
        remover=remover,
        library=LibraryService(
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
        ),
        audit=AuditService(
            background_jobs=background_jobs,
            provider_registry=provider_registry,
            local_assets=local_assets,
            image_workers=image_workers,
            publisher=events,
            database=database,
            collection_art=collection_art,
            server_copies=server_copies,
            theme_handler=download_themes,
            app_config=app_config,
        ),
        collections=collections,
        themes=themes,
        tmdb_items=tmdb_items,
        renamer=RenamerService(
            background_jobs=background_jobs,
            publisher=events,
            app_config=app_config,
            local_assets=local_assets,
            provider_registry=provider_registry,
            database=database,
            config_dir=config_dir,
        ),
        stats=StatsService(
            database=database,
            backups=backups,
            image_cache=image_cache,
            collections=collections.reader,
        ),
        needs=needs,
    )
