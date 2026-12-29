"""Helpers for direct route tests that need a runtime dependency."""

lazy import asyncio
lazy import contextlib
lazy from collections.abc import (
    AsyncGenerator,
    Awaitable,
    Callable,
    Coroutine,
    Iterable,
    Sequence,
)
lazy from contextlib import asynccontextmanager
lazy from datetime import UTC, datetime
lazy from pathlib import Path
lazy from tempfile import mkdtemp
lazy from types import ModuleType, SimpleNamespace
lazy from typing import Any, Concatenate, NamedTuple, Protocol, cast, override
lazy from uuid import uuid4

lazy import httpx2
lazy import pytest
lazy from sqlmodel.ext.asyncio.session import AsyncSession

lazy from overture.config import MediaServerConfig, Settings
lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.session import Database
lazy from overture.domain import (
    ArtLanguageFilter,
    ArtType,
    CatalogMediaType,
    JobKind,
    MediaType,
    ServerAsset,
    ServerType,
)
lazy from overture.integrations.mediux import MediuxClient
lazy from overture.integrations.tmdb import TMDBClient
lazy from overture.jobs import results as job_results
lazy from overture.jobs.runner import ManagedJob
lazy from overture.jobs.slot import JobSlot
lazy from overture.media_servers.adapters import ServerItem, ServerSection
lazy from overture.media_servers.base import BaseMediaServerProvider
lazy from overture.media_servers.health import (
    MediaServerHealthTracker,
)
lazy from overture.media_servers.registry import ProviderRegistry
lazy from overture.runtime import RuntimeServices
lazy from overture.schemas.art import ArtCandidate, SaveCollectionArtRequest
lazy from overture.schemas.base import StrictBaseModel
lazy from overture.schemas.job_snapshots import FindingSelection
lazy from overture.schemas.jobs import JobEvent
lazy from overture.schemas.library import MediaItemRead
lazy from overture.schemas.renamer import AssetIssue
lazy from overture.schemas.themes import ThemeSearchResult
lazy from overture.services.art.candidates import ArtCandidates
lazy from overture.services.art.choice import ArtSelector
lazy from overture.services.art.collection_art import CollectionArtService
lazy from overture.services.art.matcher import ArtMatcher
lazy from overture.services.art.service import ArtService
lazy from overture.services.collection_policy.delivery import CollectionDelivery
lazy from overture.services.collections.access import CollectionServers
lazy from overture.services.downloads.art import DownloadArtHandler
lazy from overture.services.downloads.queue import Download, DownloadQueue, JobTarget
lazy from overture.services.downloads.runner import DownloadRunner
lazy from overture.services.downloads.theme import DownloadThemeHandler
lazy from overture.services.downloads.youtube import YouTubeResolver
lazy from overture.services.image_workers import ImageWorkers
lazy from overture.services.items.library import emit_library_item_upserted
lazy from overture.services.local_assets.service import LocalAssets
lazy from overture.services.removal import AssetRemover
lazy from overture.services.servers.copies import ServerCopies
lazy from overture.services.servers.images import RemoteImages
lazy from overture.services.storage.assets import AssetStorage
lazy from overture.services.storage.content import Chosen, Content
lazy from overture.services.storage.image_cache import CachedOriginal, ImageCache
lazy from overture.services.sync.tmdb_enrichment import TmdbEnrichment
lazy from overture.utils.errors import OvertureError
lazy from overture.utils.locks import KeyedLock
lazy from overture.ws.events import EventPublisher, validate_event_payload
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
    images: RemoteImages | None = None,
    config_dir: Path | None = None,
    image_cache: ImageCache | None = None,
    image_workers: ImageWorkers | None = None,
) -> ServerCopies:
    """Read server copies with whatever a test hands in; the rest is unused."""
    return ServerCopies(
        image_workers=image_workers or ImageWorkers(app_config.IMAGE_WORKERS),
        images=images or unused(RemoteImages),
        image_cache=image_cache or unused(ImageCache),
        config_dir=config_dir or app_config.OVERTURE_CONFIG_DIR,
    )


def art_service(
    *,
    app_config: Settings,
    database: Database,
    asset_storage: AssetStorage,
    matcher: ArtMatcher,
    downloads: DownloadQueue,
    publisher: EventPublisher,
    candidates: ArtCandidates,
    images: RemoteImages,
    image_cache: ImageCache,
    remover: AssetRemover,
    local_assets: LocalAssets | None = None,
) -> ArtService:
    """Build the artwork service of titles, as the runtime does."""
    return ArtService(
        database=database,
        asset_storage=asset_storage,
        matcher=matcher,
        downloads=downloads,
        publisher=publisher,
        candidates=candidates,
        image_cache=image_cache,
        selector=ArtSelector(
            app_config=app_config,
            database=database,
            images=images,
            image_cache=image_cache,
        ),
        remover=remover,
        local_assets=local_assets or unused(LocalAssets),
    )


def collection_art_service(
    *,
    app_config: Settings,
    database: Database,
    matcher: ArtMatcher,
    image_workers: ImageWorkers,
    downloads: DownloadQueue,
    publisher: EventPublisher,
    provider_registry: ProviderRegistry,
    candidates: ArtCandidates,
    images: RemoteImages,
    image_cache: ImageCache,
    remover: AssetRemover,
) -> CollectionArtService:
    """Build the artwork service of collections, as the runtime does."""
    return CollectionArtService(
        database=database,
        asset_locks=KeyedLock[int | str](),
        matcher=matcher,
        image_workers=image_workers,
        publisher=publisher,
        provider_registry=provider_registry,
        candidates=candidates,
        image_cache=image_cache,
        selector=ArtSelector(
            app_config=app_config,
            database=database,
            images=images,
            image_cache=image_cache,
        ),
        remover=remover,
        server_copies=make_server_copies(
            app_config=app_config,
            images=images,
            image_cache=image_cache,
            image_workers=image_workers,
        ),
        delivery=CollectionDelivery(
            provider_registry=provider_registry,
            publisher=publisher,
            database=database,
        ),
        downloads=downloads,
    )


class NoopProviderRegistry(ProviderRegistry):
    """A registry serving one caller-supplied provider as the test server, or none.

    The provider is given what it lacks to be asked at all: the test server's
    number and configuration, its health, and collections without extras.
    """

    def __init__(self, provider: Any | None = None) -> None:
        server = getattr(provider, "server", None)
        self._test_server = (
            server if isinstance(server, MediaServerConfig) else TEST_SERVER
        )
        self._providers = {} if provider is None else {TEST_SERVER_ID: provider}
        if provider is None:
            return
        for name, value in (
            ("server_id", TEST_SERVER_ID),
            ("server", self._test_server),
            ("server_type", self._test_server.type),
            ("health", MediaServerHealthTracker()),
        ):
            if not isinstance(getattr(provider, name, None), type(value)):
                with contextlib.suppress(AttributeError):
                    setattr(provider, name, value)
        for name, value in (
            ("collections", SimpleNamespace(themes=None, smart=None)),
            (
                "require_reachable",
                lambda: BaseMediaServerProvider[Any].require_reachable(provider),
            ),
        ):
            if not hasattr(provider, name):
                with contextlib.suppress(AttributeError):
                    setattr(provider, name, value)

    @property
    @override
    def servers(self) -> tuple[MediaServerConfig, ...]:
        return (self._test_server,) if self._providers else ()


class StoredServers(NoopProviderRegistry):
    """These servers, the lead first, asked only for what is stored of them."""

    def __init__(self, *server_ids: int) -> None:
        super().__init__()
        self._providers = {
            server_id: cast("Any", SimpleNamespace(server_type=ServerType.PLEX))
            for server_id in server_ids
        }


def collection_servers(*server_ids: int) -> CollectionServers:
    """A collection's copies on these Plex servers, the lead first."""
    return CollectionServers(StoredServers(*server_ids))


class StaticImages(RemoteImages):
    """Fetch images over one caller-supplied client, recording requested URLs."""

    def __init__(
        self, client: Any = None, registry: ProviderRegistry | None = None
    ) -> None:
        super().__init__(registry or NoopProviderRegistry())
        self._client = client
        self.requested_urls: list[str] = []

    @override
    def client(self, url: str) -> httpx2.AsyncClient:
        self.requested_urls.append(url)
        return cast("httpx2.AsyncClient", self._client)


def idle_downloads() -> DownloadQueue:
    """Return a queue no runner works, so what is queued stays in it."""
    return DownloadQueue(publisher=NullEventPublisher())


def delete_before_announcing(
    monkeypatch: pytest.MonkeyPatch, module: ModuleType, database: Database
) -> None:
    """Have a title deleted between *module* storing a change to it and saying so."""

    async def deleted_first(
        item_id: int, publisher: EventPublisher, **options: Any
    ) -> MediaItemRead | None:
        async with database.write_session() as session:
            await session.delete(await session.get_one(MediaItem, item_id))
        return await emit_library_item_upserted(item_id, publisher, **options)

    monkeypatch.setattr(module, "emit_library_item_upserted", deleted_first)


def queued_targets(downloads: DownloadQueue) -> list[JobTarget]:
    """Return what the active downloads are for, in the order they were queued."""
    return [download.target for download in downloads.active]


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
    ) -> tuple[Content, str | None]:
        raise NotImplementedError


def make_runtime(
    *,
    app_config: Settings,
    database: Database,
    config_dir: Path,
    events: EventPublisher | None = None,
    provider_registry: ProviderRegistry | None = None,
    downloads: DownloadQueue | None = None,
    youtube: YouTubeResolver | None = None,
    mediux: MediuxClient | None = None,
) -> RuntimeServices:
    """Build the production services over collaborators that reach nothing outside."""
    return RuntimeServices(
        app_config,
        database=database,
        config_dir=config_dir,
        events=events or NullEventPublisher(),
        provider_registry=provider_registry or attached_registry(app_config),
        downloads=downloads or idle_downloads(),
        youtube=youtube or NoopYoutube(),
        mediux=mediux or no_mediux(),
    )


class RecordingPublisher(NullEventPublisher):
    """Records what is published, a job's and a download's events by their status.

    A sync's end is recorded as ``sync.completed``.
    """

    def __init__(self) -> None:
        self.events: list[tuple[str, Any]] = []
        self._published = asyncio.Event()

    @override
    def publish(self, event: str, payload: object = None) -> None:
        """Record *event* as the hub sends it."""
        sent = validate_event_payload(event, payload)
        if sent is not None and event in {"job", "download"}:
            event = f"{sent.get('kind', event)}.{sent['status']}"
        self.events.append((event, sent))
        self._published.set()

    async def wait_until(self, condition: Callable[[], Awaitable[bool]]) -> None:
        """Wait, one event at a time, until *condition* holds.

        Services announce every state change, so a state the test waits for
        is reached on an event rather than after some amount of time.
        """
        self._published.clear()
        while not await condition():
            await self._published.wait()
            self._published.clear()

    def names(self) -> list[str]:
        """Return just the event names, in order."""
        return [event for event, _ in self.events]

    def payloads(self, event: str) -> list[Any]:
        """Return the payloads published for one event name."""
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
    """Return *payload* with what every event of a run names, for ``sync.started``."""
    kind, status = event.split(".")
    return {
        "kind": kind,
        "status": status,
        "run_id": f"{kind}-run",
        "started_at": EARLIER,
        **payload,
    }


def job_event(event: str, payload: dict[str, Any] | None = None) -> JobEvent:
    """Return *payload* as the job event *event*, such as ``sync.started``."""
    return JobEvent.model_validate(job_payload(event, payload or {}))


async def finish_run(
    job: JobSlot, database: Database, *findings: StrictBaseModel
) -> FindingSelection:
    """Leave *findings* as the result of a finished run of *job*, and select them all.

    A selection must name something, so one of no findings names the first place.
    """
    run_id = uuid4().hex
    ended = job_event(
        f"{job.kind}.completed",
        {
            "run_id": run_id,
            "finished_at": FINISHED,
            "results_total": len(findings),
        },
    )
    await job_results.persist(database, ended, results=findings)
    job.remember(ended)
    return FindingSelection(run_id=run_id, findings=list(range(len(findings) or 1)))


async def run_findings(job: JobSlot, database: Database) -> list[dict[str, Any]]:
    """Return the stored findings of the finished run *job* shows."""
    assert job.final is not None
    run_id = job.final.run_id
    return (await job_results.results(database, run_id)).items


class JobProbe:
    """A real job slot, and the events its runs publish."""

    def __init__(self, kind: JobKind, database: Database) -> None:
        self.publisher = RecordingPublisher()
        self.slot = JobSlot(kind, self.publisher, database=database)
        #: A run on its own, for what a job hands to part of its work.
        self.job = ManagedJob(
            kind, self.publisher, database=database, remember=self.slot.remember
        )

    async def run[**P](
        self,
        body: Callable[Concatenate[ManagedJob, P], Coroutine[Any, Any, object]],
        *args: P.args,
        **kwargs: P.kwargs,
    ) -> None:
        """Run *body* to its end, raising the mistake it ended with, if it did.

        The slot reports every error as a failed run, so a test that expects
        no failure would pass over one. Only the errors a run is meant to end
        with are left to its terminal event.
        """
        failed: list[Exception] = []

        async def checked(job: ManagedJob) -> None:
            try:
                await body(job, *args, **kwargs)
            except OvertureError, OSError, httpx2.HTTPError:
                raise
            except Exception as exc:
                failed.append(exc)
                raise

        assert self.slot.start(checked)
        await self.slot.wait_idle()
        if failed:
            raise failed[0]

    @property
    def events(self) -> list[tuple[str, Any]]:
        """Every broadcast event."""
        return self.publisher.events

    def names(self) -> list[str]:
        """Return just the broadcast event names, in order."""
        return self.publisher.names()

    def terminal(self) -> JobEvent:
        """Return the run's terminal event."""
        assert self.slot.final is not None
        return self.slot.final


TEMP_IMAGE_CACHES: list[Path] = []


def make_image_cache(app_config: Settings | None = None) -> ImageCache:
    """Build an isolated image cache for a service test."""
    del app_config
    root = Path(mkdtemp(prefix="overture-image-cache-"))
    TEMP_IMAGE_CACHES.append(root)
    return ImageCache(root / "cache", root / "uploads", workers=ImageWorkers(1))


async def cached(cache: ImageCache, data: bytes) -> CachedOriginal:
    """Keep *data* in *cache* and return where it is kept."""
    original = await cache.original((await cache.keep(data)).facts.content_hash)
    assert original is not None
    return original


def static_images(
    data: bytes,
    media_type: str = "image/jpeg",
    registry: ProviderRegistry | None = None,
) -> StaticImages:
    """Return image clients whose every host serves *data*."""
    return StaticImages(
        httpx2.AsyncClient(
            transport=httpx2.MockTransport(
                lambda _request: httpx2.Response(
                    200, content=data, headers={"Content-Type": media_type}
                )
            )
        ),
        registry,
    )


class Downloads(NamedTuple):
    """A real download queue and the runner that works it."""

    queue: DownloadQueue
    runner: DownloadRunner
    database: Database

    async def add(
        self, target: JobTarget, title: str = "Movie", *, supersede: bool = True
    ) -> Download:
        """Queue a download for *target* in a transaction of its own."""
        async with self.database.write_session() as session:
            queued = self.queue.queue_job(session, target, title, supersede=supersede)
        return queued.download

    async def run(self, target: JobTarget, title: str = "Movie") -> Download:
        """Queue a download for *target* and run it to its end."""
        download = await self.add(target, title)
        await self.runner.run(download)
        return download


def make_theme_handler(
    youtube_resolver: Any,
    provider: Any = None,
    *,
    provider_registry: ProviderRegistry | None = None,
    publisher: EventPublisher | None = None,
    asset_locks: KeyedLock[int | str] | None = None,
    database: Database,
) -> DownloadThemeHandler:
    """Fetch themes from a stand-in for YouTube, and send collections theirs."""
    return DownloadThemeHandler(
        youtube_resolver=youtube_resolver,
        delivery=CollectionDelivery(
            provider_registry=provider_registry or NoopProviderRegistry(provider),
            publisher=publisher or NullEventPublisher(),
            database=database,
        ),
        asset_locks=asset_locks or KeyedLock[int | str](),
        database=database,
    )


def make_downloads(
    publisher: EventPublisher,
    *,
    provider: Any | None = None,
    provider_registry: ProviderRegistry | None = None,
    asset_storage: AssetStorage | None = None,
    images: RemoteImages | None = None,
    youtube_resolver: Any | None = None,
    app_config: Settings,
    database: Database,
    image_cache: ImageCache | None = None,
    collection_art: CollectionArtService | None = None,
) -> Downloads:
    """Wire a real download queue and runner with the test's external collaborators."""
    queue = DownloadQueue(publisher=publisher)
    registry = provider_registry or NoopProviderRegistry(provider)
    storage = asset_storage or AssetStorage(app_config=app_config)
    art = collection_art or unused(CollectionArtService)

    async def fetch_collection_art(
        collection_id: int, art_type: ArtType, body: SaveCollectionArtRequest
    ) -> Chosen:
        return await art.fetch(collection_id, art_type, body, wait=True)

    runner = DownloadRunner(
        queue=queue,
        fetch_collection_art=fetch_collection_art,
        delivery=CollectionDelivery(
            provider_registry=registry, publisher=publisher, database=database
        ),
        art_handler=DownloadArtHandler(
            asset_storage=storage,
            image_cache=image_cache or make_image_cache(app_config),
            images=images or unused(RemoteImages),
            app_config=app_config,
            database=database,
        ),
        theme_handler=make_theme_handler(
            youtube_resolver or unused(YouTubeResolver),
            provider_registry=registry,
            publisher=publisher,
            asset_locks=storage.asset_locks,
            database=database,
        ),
        provider_registry=registry,
        publisher=publisher,
        asset_locks=storage.asset_locks,
        app_config=app_config,
        database=database,
    )
    return Downloads(queue, runner, database)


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
