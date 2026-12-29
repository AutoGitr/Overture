"""Application runtime service container."""

lazy import asyncio
lazy import faulthandler
lazy import inspect
lazy import logging
lazy import sys
lazy from collections.abc import Awaitable, Callable
lazy from dataclasses import dataclass
lazy from functools import partial
lazy from pathlib import Path

lazy from sqlalchemy.exc import SQLAlchemyError
lazy from sqlmodel import text

lazy from overture.config import Settings
lazy from overture.db.session import Database
lazy from overture.domain import MediaServerState, ScheduleKind
lazy from overture.integrations.mdblist import MDBListClient
lazy from overture.integrations.mediux import MediuxClient
lazy from overture.integrations.tmdb import TMDBClient
lazy from overture.jobs.registry import Jobs
lazy from overture.media_servers.registry import Provider, ProviderRegistry
lazy from overture.runtime_paths import (
    database_path,
    database_url,
    image_cache_path,
    uploads_path,
)
lazy from overture.services.art.candidates import ArtCandidates
lazy from overture.services.art.choice import ArtSelector
lazy from overture.services.art.collection_art import CollectionArtService
lazy from overture.services.art.matcher import ArtMatcher
lazy from overture.services.art.service import ArtService
lazy from overture.services.art_sets import ArtSets
lazy from overture.services.asset_removals import AssetRemovals
lazy from overture.services.asset_runs.run import AssetRuns
lazy from overture.services.assets import AssetsService
lazy from overture.services.audit.context import AuditContext
lazy from overture.services.audit.service import AuditService
lazy from overture.services.auth.service import AuthService
lazy from overture.services.backup.files import BackupStore
lazy from overture.services.backup.service import BackupService
lazy from overture.services.catalog.service import CatalogService
lazy from overture.services.collection_policy.delivery import CollectionDelivery
lazy from overture.services.collections.service import CollectionsService
lazy from overture.services.downloads.art import DownloadArtHandler
lazy from overture.services.downloads.queue import DownloadQueue
lazy from overture.services.downloads.runner import DownloadRunner
lazy from overture.services.downloads.theme import DownloadThemeHandler
lazy from overture.services.downloads.youtube import (
    YouTubeResolver,
    theme_runtime_available,
)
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
lazy from overture.services.schedules.named import NamedSchedules
lazy from overture.services.schedules.scheduler import SchedulerService
lazy from overture.services.servers.copies import ServerCopies
lazy from overture.services.servers.images import RemoteImages
lazy from overture.services.servers.listing import ServerListing
lazy from overture.services.servers.roster import MediaServerRoster
lazy from overture.services.settings import SettingsService
lazy from overture.services.stats import StatsService
lazy from overture.services.storage.assets import AssetStorage
lazy from overture.services.storage.image_cache import ImageCache
lazy from overture.services.sync.engine import SyncEngine
lazy from overture.services.themes import ThemesService
lazy from overture.services.tmdb_items import TmdbItemsService
lazy from overture.utils.file import process_owner
lazy from overture.utils.temporary import clean_abandoned_operations
lazy from overture.utils.threads import owned_thread
lazy from overture.version import APP_VERSION
lazy from overture.ws.connection_manager import ConnectionManager
lazy from overture.ws.events import EventPublisher

logger = logging.getLogger(__name__)

type LifecycleOperation = Callable[[], Awaitable[None] | None]


#: Seconds the runtime's own teardown may take before shutdown reports it stuck.
SHUTDOWN_TIMEOUT = 30


@dataclass(slots=True, frozen=True)
class LifecycleService:
    """One runtime service and the operations that own its lifetime."""

    name: str
    start: LifecycleOperation
    #: ``None`` for a service whose only work is jobs, which stop with the rest.
    stop: LifecycleOperation | None = None


class RuntimeServices:
    """Build every long-lived service, and own their start-up and shutdown order."""

    _ping_task: asyncio.Task[None] | None = None
    _connectivity_task: asyncio.Task[None] | None = None
    _shutdown_task: asyncio.Task[None] | None = None
    #: The shutdown step under way, which a teardown that overruns names.
    _stopping: str | None = None

    def __init__(
        self,
        app_settings: Settings,
        *,
        database: Database | None = None,
        config_dir: Path | None = None,
        events: EventPublisher | None = None,
        provider_registry: ProviderRegistry | None = None,
        downloads: DownloadQueue | None = None,
        youtube: YouTubeResolver | None = None,
        mediux: MediuxClient | None = None,
    ) -> None:
        """Wire the production services; a collaborator given replaces its own."""
        self._started = set[str]()
        self._shutdown_errors = list[str]()
        self.app_settings = app_settings
        self.config_dir = config_dir or app_settings.OVERTURE_CONFIG_DIR
        self.database = database or Database(database_url(self.config_dir))
        # A service only others hold stays a local.

        # Infrastructure: events, storage, images and the clients of outside services.
        self.websockets = ConnectionManager()
        self.notifier = RunNotifier(app_config=app_settings, database=self.database)
        self.events: EventPublisher = events or NotifyingPublisher(
            self.websockets, self.notifier
        )
        self.image_workers = ImageWorkers(app_settings.IMAGE_WORKERS)
        self.asset_storage = AssetStorage(app_config=app_settings)
        image_cache = ImageCache(
            image_cache_path(self.config_dir),
            uploads_path(self.config_dir),
            workers=self.image_workers,
        )
        local_assets = LocalAssets(
            asset_storage=self.asset_storage,
            image_workers=self.image_workers,
            image_cache=image_cache,
            database=self.database,
            publisher=self.events,
        )
        self.tmdb = TMDBClient(app_config=app_settings)
        self.mediux = mediux or MediuxClient(app_version=APP_VERSION)
        self.youtube = youtube or YouTubeResolver(
            self.config_dir,
            download_workers=app_settings.THEME_DOWNLOAD_WORKERS,
            cookies_file=app_settings.youtube_cookies_file,
        )
        self.provider_registry = provider_registry or ProviderRegistry(
            app_config=app_settings
        )
        self.images = RemoteImages(self.provider_registry)
        self.jobs = Jobs(self.events, database=self.database)
        self.scheduler = SchedulerService(app_config=app_settings)

        # Art primitives: finding, choosing, storing and removing artwork.
        candidates = ArtCandidates(
            database=self.database,
            provider_registry=self.provider_registry,
            tmdb_client=self.tmdb,
            mediux=self.mediux,
            app_config=app_settings,
        )
        self.art_matcher = ArtMatcher(
            database=self.database,
            image_workers=self.image_workers,
            local_assets=local_assets,
            provider_registry=self.provider_registry,
            candidates=candidates,
            images=self.images,
            # Twice the image workers keeps the process pool fed while one batch is
            # still downloading, without flooding the image hosts.
            compare_concurrency=max(2, app_settings.IMAGE_WORKERS * 2),
        )
        self.remover = AssetRemover(
            asset_storage=self.asset_storage,
            provider_registry=self.provider_registry,
            database=self.database,
        )
        delivery = CollectionDelivery(
            provider_registry=self.provider_registry,
            publisher=self.events,
            database=self.database,
        )
        server_copies = ServerCopies(
            image_workers=self.image_workers,
            images=self.images,
            image_cache=image_cache,
            config_dir=self.config_dir,
        )
        art_selector = ArtSelector(
            app_config=app_settings,
            database=self.database,
            images=self.images,
            image_cache=image_cache,
        )
        self.downloads = downloads or DownloadQueue(publisher=self.events)
        self.collection_art = CollectionArtService(
            database=self.database,
            asset_locks=self.asset_storage.asset_locks,
            matcher=self.art_matcher,
            image_workers=self.image_workers,
            publisher=self.events,
            provider_registry=self.provider_registry,
            candidates=candidates,
            image_cache=image_cache,
            selector=art_selector,
            remover=self.remover,
            server_copies=server_copies,
            delivery=delivery,
            downloads=self.downloads,
        )

        # Feature services.
        download_themes = DownloadThemeHandler(
            youtube_resolver=self.youtube,
            delivery=delivery,
            asset_locks=self.asset_storage.asset_locks,
            database=self.database,
        )
        self.download_runner = DownloadRunner(
            queue=self.downloads,
            art_handler=DownloadArtHandler(
                asset_storage=self.asset_storage,
                image_cache=image_cache,
                images=self.images,
                app_config=app_settings,
                database=self.database,
            ),
            fetch_collection_art=partial(self.collection_art.fetch, wait=True),
            delivery=delivery,
            theme_handler=download_themes,
            provider_registry=self.provider_registry,
            publisher=self.events,
            asset_locks=self.asset_storage.asset_locks,
            app_config=app_settings,
            database=self.database,
        )
        self.backups = BackupService(
            scheduler=self.scheduler,
            jobs=self.jobs,
            store=BackupStore(
                database_path(self.config_dir),
                self.config_dir / "backups",
                timezone=app_settings.tzinfo,
            ),
            image_cache=image_cache,
            app_config=app_settings,
            database=self.database,
        )
        self.themes = ThemesService(
            database=self.database,
            asset_storage=self.asset_storage,
            downloads=self.downloads,
            publisher=self.events,
            youtube_resolver=self.youtube,
            remover=self.remover,
        )
        self.art = ArtService(
            database=self.database,
            asset_storage=self.asset_storage,
            matcher=self.art_matcher,
            downloads=self.downloads,
            publisher=self.events,
            candidates=candidates,
            image_cache=image_cache,
            selector=art_selector,
            remover=self.remover,
            local_assets=local_assets,
        )
        self.needs = AssetNeeds(
            database=self.database, provider_registry=self.provider_registry
        )
        self.collections = CollectionsService(
            needs=self.needs,
            tmdb=self.tmdb,
            mdblist=MDBListClient(app_config=app_settings),
            art=self.collection_art,
            remover=self.remover,
            database=self.database,
            provider_registry=self.provider_registry,
            publisher=self.events,
            downloads=self.downloads,
            asset_locks=self.asset_storage.asset_locks,
            images=self.images,
            app_config=app_settings,
        )
        self.catalog = CatalogService(
            scheduler=self.scheduler,
            jobs=self.jobs,
            publisher=self.events,
            app_config=app_settings,
            database=self.database,
            config_dir=self.config_dir,
            needs=self.needs,
            app_version=APP_VERSION,
        )

        self.tmdb_items = TmdbItemsService(
            app_config=app_settings,
            database=self.database,
            tmdb_client=self.tmdb,
            art=self.art,
            art_selector=art_selector,
            themes=self.themes,
            downloads=self.downloads,
            asset_locks=self.asset_storage.asset_locks,
            publisher=self.events,
            catalog=self.catalog.browser,
        )
        self.auth = AuthService(app_settings, self.database)
        self.sync = SyncEngine(
            tmdb_client=self.tmdb,
            jobs=self.jobs,
            app_config=app_settings,
            database=self.database,
            downloads=self.downloads,
            asset_locks=self.asset_storage.asset_locks,
            provider_registry=self.provider_registry,
            publisher=self.events,
            local_assets=local_assets,
            config_dir=self.config_dir,
            groups=self.collections.groups,
            server_copies=server_copies,
        )
        self.assets = AssetsService(
            jobs=self.jobs,
            runs=AssetRuns(
                downloads=self.downloads,
                asset_locks=self.asset_storage.asset_locks,
                provider_registry=self.provider_registry,
                local_assets=local_assets,
                art_matcher=self.art_matcher,
                collection_art=self.collection_art,
                candidates=candidates,
                youtube_resolver=self.youtube,
                app_config=app_settings,
                database=self.database,
            ),
        )
        self.schedules = NamedSchedules(
            {
                ScheduleKind.ASSETS: self.assets.run_schedule,
                ScheduleKind.SYNC: self.sync.run_schedule,
            },
            provider_registry=self.provider_registry,
            scheduler=self.scheduler,
            publisher=self.events,
            database=self.database,
        )
        self.art_sets = ArtSets(
            database=self.database,
            mediux=self.mediux,
            art=self.art,
            collection_art=self.collection_art,
            tmdb_items=self.tmdb_items,
        )
        self.library = LibraryService(
            database=self.database,
            downloads=self.downloads,
            publisher=self.events,
            asset_storage=self.asset_storage,
            image_cache=image_cache,
            provider_registry=self.provider_registry,
            images=self.images,
        )
        self.removals = AssetRemovals(
            art=self.art,
            themes=self.themes,
            collection_art=self.collection_art,
            collection_themes=self.collections.themes,
        )
        self.audit = AuditService(
            jobs=self.jobs,
            context=AuditContext(
                provider_registry=self.provider_registry,
                local_assets=local_assets,
                server_copies=server_copies,
                database=self.database,
                collection_art=self.collection_art,
                theme_handler=download_themes,
                publisher=self.events,
            ),
            app_config=app_settings,
        )
        self.renamer = RenamerService(
            jobs=self.jobs,
            publisher=self.events,
            app_config=app_settings,
            local_assets=local_assets,
            provider_registry=self.provider_registry,
            database=self.database,
        )
        self.stats = StatsService(
            database=self.database,
            backups=self.backups,
            image_cache=image_cache,
            collections=self.collections.reader,
        )
        self.notifications = NotificationSettings(
            database=self.database, notifier=self.notifier
        )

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
        return JobSnapshots(jobs=self.jobs, database=self.database)

    def realtime_snapshot(self) -> RealtimeSnapshotBuilder:
        """Return a builder of one realtime snapshot from the live services."""
        return RealtimeSnapshotBuilder(
            jobs=self.jobs,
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
            LifecycleService("jobs", self.jobs.resume, self.jobs.stop),
            LifecycleService("backups", self.backups.start, self.backups.stop),
            LifecycleService("schedules", self.schedules.start, self.schedules.stop),
            LifecycleService("catalog", self.catalog.start),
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

        await owned_thread(clean_abandoned_operations, self.config_dir)
        faulthandler.enable()
        await self.database.initialize(self.backups.backup_before_upgrade)
        await MediaServerRoster(
            database=self.database, provider_registry=self.provider_registry
        ).reconcile()
        await self.needs.apply_all()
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

    def _announce_media_server(self, provider: Provider) -> None:
        """Tell clients a media server went down or came back."""
        # Shutting down closes the sockets an event would reach.
        if self._shutdown_task is not None:
            return
        self.events.publish("media-server.status", media_server_status(provider))

    @staticmethod
    def _observe_task(task: asyncio.Task[None]) -> None:
        if not task.cancelled() and (failure := task.exception()) is not None:
            logger.error("Runtime task failed: %s", task.get_name(), exc_info=failure)

    async def _stop(self) -> None:
        """Stop runtime services in reverse dependency order."""
        logger.info("Overture shutting down")
        await self._cancel_background_task("websocket ping", self._ping_task)
        await self._cancel_background_task(
            "connectivity check", self._connectivity_task
        )
        await self._shutdown_step("scheduler", self.scheduler.stop)
        self._started.discard("scheduler")
        for service in reversed(self._lifecycle()):
            if service.name in self._started:
                if service.stop is not None:
                    await self._shutdown_step(service.name, service.stop)
                self._started.discard(service.name)
        await self._shutdown_step("collection sources", self.collections.close)
        await self._shutdown_step("notifications", self.notifier.close)
        await self._shutdown_step("websockets", self.websockets.close)
        await self._shutdown_step("authentication", self.auth.close)
        await self._shutdown_step("art matcher", self.art_matcher.close)
        await self._shutdown_step("provider registry", self.provider_registry.close)
        await self._shutdown_step("image clients", self.images.close)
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
            "database": False,
            "theme_runtime": theme_runtime_available(),
            "downloads": self.download_runner.healthy,
            "image_workers": self.image_workers.healthy,
            "schedules": self.schedules.healthy,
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

    async def _log_connectivity(self) -> None:
        """Report once, after startup, which external services answer."""
        config = self.app_settings
        status = await self.settings_service().connectivity()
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
