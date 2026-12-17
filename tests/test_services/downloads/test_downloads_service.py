"""Full download manager processing paths with isolated DB and fake upstreams."""

lazy import asyncio
lazy import threading
lazy from collections.abc import Collection
lazy from contextlib import AsyncExitStack
lazy from datetime import UTC, datetime
lazy from io import BytesIO
lazy from pathlib import Path
lazy from typing import Any, cast
lazy from unittest.mock import AsyncMock

lazy import httpx2
lazy import pytest
lazy from PIL import Image
lazy from sqlalchemy.ext.asyncio import async_sessionmaker
lazy from sqlmodel import select
lazy from sqlmodel.ext.asyncio.session import AsyncSession

lazy from overture.catalog_contract.contract import is_object
lazy from overture.config import Settings
lazy from overture.db.ledger import read_asset
lazy from overture.db.models.download_job import DownloadJob
lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.models.saved_schedule import SavedSchedule
lazy from overture.db.models.season import Season
lazy from overture.db.models.settings import AppSettings
lazy from overture.db.session import Database
lazy from overture.domain import (
    ArtType,
    JobStatus,
    JobType,
    MediaServerState,
    MediaType,
    ScheduleKind,
    ServerAsset,
    ServerType,
)
lazy from overture.media_servers.errors import MediaServerError
lazy from overture.media_servers.plex import PlexProvider
lazy from overture.repositories.downloads import DownloadJobRepository
lazy from overture.schemas.downloads import DownloadJobEvent
lazy from overture.services.downloads import art as art_module
lazy from overture.services.downloads.art import DownloadArtHandler
lazy from overture.services.downloads.events import DownloadEventPublisher, job_target
lazy from overture.services.downloads.queue import DownloadQueue, JobTarget
lazy from overture.services.downloads.results import (
    DownloadedArt,
    DownloadedTheme,
    PreparedDownload,
)
lazy from overture.services.downloads.selections import queue_saved_selection_downloads
lazy from overture.services.downloads.theme import DownloadThemeHandler
lazy from overture.services.downloads.watch import DownloadOutcome
lazy from overture.services.downloads.youtube import (
    DownloadError,
    ThemeAudio,
    YouTubeResolver,
)
lazy from overture.services.image_workers import ImageWorkers
lazy from overture.services.storage import media_files
lazy from overture.services.storage.assets import AssetStorage
lazy from overture.services.storage.media_files import StoredFile
lazy from overture.utils.hashing import compute_bytes_hash
lazy from overture.utils.image_fetch import (
    RATE_LIMIT_RETRIES,
    FetchedImage,
    ImageHostUnreachableError,
    RateLimitedError,
)
lazy from overture.utils.phash import PHASH_HEX_LENGTH
lazy from overture.utils.progress import ProgressCallback, ProgressUpdate
lazy from overture.utils.waiting import someone_waits, waited_on
lazy from tests.helpers.collection_helpers import stored_collection
lazy from tests.helpers.factories import (
    file_hash_of,
    file_of,
    theme_file_hash,
    theme_of,
)
lazy from tests.helpers.media_servers import (
    TEST_SERVER_ID,
    configure,
    served_item,
    server_of,
)
lazy from tests.helpers.runtime_helpers import (
    Downloads,
    NoopProviderRegistry,
    RecordingPublisher,
    StaticImageClients,
    make_downloads,
    make_image_cache,
    unused,
)
lazy from tests.helpers.waits import HANG_GUARD


@pytest.mark.parametrize(
    "initial", [None, JobStatus.RUNNING, JobStatus.DONE, JobStatus.CANCELLED]
)
async def test_unexpected_processing_failure_preserves_terminal_jobs_and_settles_watch(
    initial: JobStatus | None,
    monkeypatch: pytest.MonkeyPatch,
    app_config: Settings,
    database: Database,
) -> None:
    if initial is not None:
        async with database.write_session() as session:
            session.add(MediaItem(id=1, title="Movie", media_type=MediaType.MOVIE))
            await session.flush()
            session.add(
                DownloadJob(
                    id="unexpected",
                    created_at=datetime(2026, 1, 1, tzinfo=UTC),
                    media_item_id=1,
                    job_type=JobType.THEME,
                    target_url="abcDEF123_4",
                    status=initial,
                    completed_at=datetime(2026, 1, 1, tzinfo=UTC)
                    if initial in {JobStatus.DONE, JobStatus.CANCELLED}
                    else None,
                )
            )
    publisher = RecordingPublisher()
    queue, runner = _download_manager(
        publisher,
        provider=RefreshingProvider(),
        image_workers=ImageWorkers(app_config.IMAGE_WORKERS),
        youtube_resolver=unused(YouTubeResolver),
        app_config=app_config,
        database=database,
    )
    monkeypatch.setattr(
        runner, "_run_job", AsyncMock(side_effect=RuntimeError("internal failure"))
    )

    with queue.watch() as watch:
        watch.tracking("Movie")("unexpected")
        await runner.process_job("unexpected")
        watch.close()
        outcomes = [outcome async for outcome in watch.stream()]

    assert outcomes == [
        DownloadOutcome(
            "Movie",
            "Download failed"
            if initial is JobStatus.RUNNING
            else "the download did not run",
        )
    ]
    async with database.read_session() as session:
        stored = await session.get(DownloadJob, "unexpected")
    if initial is None:
        assert stored is None
    else:
        assert stored is not None
        assert stored.status is (
            JobStatus.FAILED if initial is JobStatus.RUNNING else initial
        )
        assert stored.completed_at is not None
    assert [name for name, _ in publisher.events] == (
        ["download.failed"] if initial is JobStatus.RUNNING else []
    )


async def test_unpersistable_failure_stops_the_lane_and_still_settles_watch(
    monkeypatch: pytest.MonkeyPatch,
    app_config: Settings,
    database: Database,
) -> None:
    async with database.write_session() as session:
        session.add(MediaItem(id=1, title="Movie", media_type=MediaType.MOVIE))
        await session.flush()
        session.add(
            DownloadJob(
                id="unsaved",
                created_at=datetime(2026, 1, 1, tzinfo=UTC),
                media_item_id=1,
                job_type=JobType.THEME,
                status=JobStatus.RUNNING,
            )
        )
    queue, runner = _download_manager(
        RecordingPublisher(),
        provider=RefreshingProvider(),
        image_workers=ImageWorkers(app_config.IMAGE_WORKERS),
        youtube_resolver=unused(YouTubeResolver),
        app_config=app_config,
        database=database,
    )
    original = RuntimeError("operation failed")
    monkeypatch.setattr(runner, "_run_job", AsyncMock(side_effect=original))
    monkeypatch.setattr(
        runner, "fail_job", AsyncMock(side_effect=OSError("database failed"))
    )
    with queue.watch() as watch:
        watch.tracking("Movie")("unsaved")
        with pytest.raises(
            RuntimeError, match="failure persistence unavailable"
        ) as raised:
            await runner.process_job("unsaved")
        watch.close()
        outcomes = [outcome async for outcome in watch.stream()]
    assert raised.value.__cause__ is original
    assert outcomes == [DownloadOutcome("Movie", "the download did not run")]
    async with database.read_session() as session:
        stored = await session.get(DownloadJob, "unsaved")
    assert stored is not None
    assert stored.status is JobStatus.RUNNING


async def test_start_stops_interrupted_job_before_workers_claim_it(
    monkeypatch: pytest.MonkeyPatch,
    app_config: Settings,
    database: Database,
) -> None:
    async with database.write_session() as session:
        session.add(MediaItem(id=1, title="Movie", media_type=MediaType.MOVIE))
        await session.flush()
        session.add(
            DownloadJob(
                id="interrupted",
                created_at=datetime(2026, 1, 1, tzinfo=UTC),
                media_item_id=1,
                job_type=JobType.THEME,
                target_url="abcDEF123_4",
                status=JobStatus.RUNNING,
                progress_percent=67,
            )
        )
    runner = _download_manager(
        RecordingPublisher(),
        provider=RefreshingProvider(),
        image_workers=ImageWorkers(app_config.IMAGE_WORKERS),
        youtube_resolver=unused(YouTubeResolver),
        app_config=app_config,
        database=database,
    ).runner
    release = asyncio.Event()

    async def worker(_lane: JobType) -> None:
        await release.wait()

    monkeypatch.setattr(runner, "_worker", worker)
    try:
        await runner.start()
        await runner.start()
        assert runner.healthy
        async with database.read_session() as session:
            stored = await session.get(DownloadJob, "interrupted")
        assert stored is not None
        assert stored.status is JobStatus.CANCELLED
        assert stored.progress_percent == 67
        assert stored.completed_at is not None
        assert stored.target_url == "abcDEF123_4"
    finally:
        release.set()
        await runner.stop()


def _jpeg_bytes() -> bytes:
    buffer = BytesIO()
    Image.new("RGB", (4, 6), color="blue").save(buffer, format="JPEG")
    return buffer.getvalue()


class RefreshingProvider:
    server_type = ServerType.PLEX

    def __init__(self, headers: dict[str, str] | None = None) -> None:
        #: Each refreshed item, with the assets unlocked for it.
        self.refreshed: list[tuple[str, tuple[ServerAsset, ...]]] = []
        self.headers = headers or {}
        self.download_header_urls: list[str] = []

    async def refresh_item(
        self, item_id: str, *, unlock: Collection[ServerAsset]
    ) -> None:
        self.refreshed.append((item_id, tuple(sorted(unlock))))

    def get_download_headers(self, url: str) -> dict[str, str]:
        self.download_header_urls.append(url)
        return self.headers


def _download_manager(
    publisher: RecordingPublisher,
    *,
    provider: RefreshingProvider | PlexProvider,
    image_workers: ImageWorkers,
    youtube_resolver: YouTubeResolver,
    image_clients: StaticImageClients | None = None,
    app_config: Settings,
    database: Database,
) -> Downloads:
    return make_downloads(
        publisher,
        provider_registry=NoopProviderRegistry(provider),
        asset_storage=AssetStorage(app_config=app_config),
        image_workers=image_workers,
        image_clients=image_clients or StaticImageClients(),
        youtube_resolver=youtube_resolver,
        app_config=app_config,
        database=database,
    )


async def _noop_progress(_update: ProgressUpdate) -> None:
    """Discard progress reports in tests that do not assert on them."""


@pytest.mark.parametrize("job_type", list(JobType))
async def test_start_cancels_jobs_left_by_a_previous_run(
    job_type: JobType,
    monkeypatch: pytest.MonkeyPatch,
    *,
    app_config: Settings,
    database: Database,
) -> None:
    queue, runner = _download_manager(
        RecordingPublisher(),
        provider=RefreshingProvider(),
        image_workers=ImageWorkers(app_config.IMAGE_WORKERS),
        youtube_resolver=unused(YouTubeResolver),
        app_config=app_config,
        database=database,
    )
    release = asyncio.Event()

    async def worker(_lane: JobType) -> None:
        await release.wait()

    monkeypatch.setattr(runner, "_worker", worker)
    target = (
        JobTarget.art(1, ArtType.POSTER, "https://images.test/original.jpg")
        if job_type is JobType.ART
        else JobTarget.theme(1, "abcDEF123_4")
        if job_type is JobType.THEME
        else JobTarget.collection_theme(1, "Saga", "abcDEF123_4")
    )
    async with database.write_session() as session:
        session.add(MediaItem(id=1, media_type=MediaType.MOVIE, title="Movie"))
        await session.flush()
        session.add(
            stored_collection(
                id=1,
                server_item_id="collection-1",
                media_type=MediaType.MOVIE,
            )
        )
        await session.flush()
        original_id, _ = await queue.queue_job(session, target)
    try:
        await runner.start()
        async with database.read_session() as session:
            job = await session.get(DownloadJob, original_id)
        assert job is not None
        assert job.status is JobStatus.CANCELLED
        assert job.error_message is not None
    finally:
        release.set()
        await runner.stop()


@pytest.mark.parametrize("fails", [False, True])
async def test_shutdown_owns_remote_upload_until_it_settles(
    monkeypatch: pytest.MonkeyPatch,
    *,
    fails: bool,
    app_config: Settings,
    database: Database,
) -> None:
    async with database.write_session() as session:
        session.add(
            stored_collection(
                id=1,
                server_item_id="collection-1",
                media_type=MediaType.MOVIE,
            )
        )
    entered, release = asyncio.Event(), asyncio.Event()
    provider = PlexProvider(
        server=server_of(app_config), server_id=TEST_SERVER_ID, app_config=app_config
    )

    async def upload(_server_id: str, _data: bytes) -> str:
        entered.set()
        await release.wait()
        if fails:
            raise MediaServerError("Upload outcome unknown")
        return "remote-theme"

    assert provider.collections is not None
    monkeypatch.setattr(provider.collections.themes, "upload", upload)
    publisher = RecordingPublisher()
    queue, runner = _download_manager(
        publisher,
        provider=provider,
        image_workers=ImageWorkers(app_config.IMAGE_WORKERS),
        youtube_resolver=unused(YouTubeResolver),
        app_config=app_config,
        database=database,
    )
    monkeypatch.setattr(
        runner.theme_handler,
        "download_youtube",
        AsyncMock(
            return_value=(
                b"audio",
                DownloadedTheme(youtube_id="abcDEF123_4", title="Theme", duration=60),
            )
        ),
    )
    await runner.start()
    stopping: asyncio.Task[None] | None = None
    try:
        with queue.watch() as watch:
            async with database.write_session() as session:
                job_id, _ = await queue.queue_job(
                    session,
                    JobTarget.collection_theme(1, "Saga", "abcDEF123_4"),
                )
            watch.tracking("Saga")(job_id)
            await queue.committed(session)
            await asyncio.wait_for(entered.wait(), timeout=HANG_GUARD)
            stopping = asyncio.create_task(runner.stop())
            await asyncio.sleep(0)
            assert not stopping.done()
            release.set()
            await asyncio.wait_for(stopping, timeout=HANG_GUARD)
            watch.close()
            (outcome,) = [outcome async for outcome in watch.stream()]
        async with database.read_session() as session:
            stored = await session.get(DownloadJob, job_id)
            assert stored is not None
            assert stored.status is (JobStatus.FAILED if fails else JobStatus.DONE)
        assert (outcome.error is not None, outcome.cancelled) == (fails, False)
        terminal = [
            event
            for event, _ in publisher.events
            if event in {"download.completed", "download.failed", "download.cancelled"}
        ]
        assert terminal == ["download.failed" if fails else "download.completed"]
    finally:
        release.set()
        await runner.stop()
        if stopping is not None:
            await stopping


async def test_process_art_job_downloads_writes_hashes_and_refreshes_provider(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    isolated_session_factory: async_sessionmaker[AsyncSession],
    *,
    app_config: Settings,
    database: Database,
) -> None:
    provider = RefreshingProvider()
    publisher = RecordingPublisher()
    image_workers = ImageWorkers(app_config.IMAGE_WORKERS)

    async def fake_private_url(_url: str) -> bool:
        return False

    async def fake_fetch_image(
        _url: str, _client: httpx2.AsyncClient, **_kwargs: object
    ) -> FetchedImage:
        return FetchedImage(_jpeg_bytes(), "image/jpeg")

    async def fake_phash(_data: bytes) -> str:
        return "0" * PHASH_HEX_LENGTH

    monkeypatch.setattr(art_module, "is_private_url", fake_private_url)
    monkeypatch.setattr(art_module, "fetch_image", fake_fetch_image)
    monkeypatch.setattr(image_workers, "compute_from_bytes", fake_phash)

    movie_dir = tmp_path / "Movie"
    movie_dir.mkdir()
    async with isolated_session_factory() as session:
        item = served_item(
            id=1,
            media_type=MediaType.MOVIE,
            title="Movie",
            folder_path=str(movie_dir),
            server_item_id="plex-1",
        )
        session.add(item)
        await session.flush()
        session.add(
            DownloadJob(
                id="job-art",
                media_item_id=1,
                job_type=JobType.ART,
                art_type=ArtType.POSTER,
                target_url="https://images.test/poster.jpg",
                created_at=datetime(2026, 1, 1, tzinfo=UTC),
            )
        )
        await session.commit()

    queue, runner = _download_manager(
        publisher,
        provider=provider,
        image_workers=image_workers,
        youtube_resolver=unused(YouTubeResolver),
        app_config=app_config,
        database=database,
    )
    with queue.watch() as watch:
        watch.tracking("Movie (poster)")("job-art")
        await runner.process_job("job-art")
        watch.close()
        settled = [outcome async for outcome in watch.stream()]

    assert settled == [DownloadOutcome("Movie (poster)", None)]

    async with isolated_session_factory() as session:
        job = await session.get(DownloadJob, "job-art")
        item = await session.get(MediaItem, 1)
        assert item is not None

    assert job is not None
    assert job.status == "done"
    poster = read_asset(item, ServerAsset.POSTER)
    assert file_hash_of(poster)
    assert file_of(poster).fingerprint == "0" * PHASH_HEX_LENGTH
    assert (movie_dir / "poster.jpg").is_file()
    assert provider.refreshed == [("plex-1", ("poster",))]
    assert [event for event, _ in publisher.events] == [
        "download.started",
        "download.progress",
        "download.progress",
        "download.progress",
        "download.completed",
        "library.item.upserted",
    ]


@pytest.mark.parametrize("identical", [True, False])
async def test_art_job_writes_only_when_the_bytes_differ(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    isolated_session_factory: async_sessionmaker[AsyncSession],
    identical: bool,
    *,
    app_config: Settings,
    database: Database,
) -> None:
    """A download identical to the file on disk records it and writes nothing."""
    provider = RefreshingProvider()
    publisher = RecordingPublisher()
    image_workers = ImageWorkers(app_config.IMAGE_WORKERS)
    downloaded = _jpeg_bytes()

    async def fake_private_url(_url: str) -> bool:
        return False

    async def fake_fetch_image(
        _url: str, _client: httpx2.AsyncClient, **_kwargs: object
    ) -> FetchedImage:
        return FetchedImage(downloaded, "image/jpeg")

    async def fake_phash(_data: bytes) -> str:
        return "0" * PHASH_HEX_LENGTH

    monkeypatch.setattr(art_module, "is_private_url", fake_private_url)
    monkeypatch.setattr(art_module, "fetch_image", fake_fetch_image)
    monkeypatch.setattr(image_workers, "compute_from_bytes", fake_phash)

    movie_dir = tmp_path / "Movie"
    movie_dir.mkdir()
    poster = movie_dir / "poster.jpg"
    poster.write_bytes(downloaded if identical else b"an older poster")
    before = poster.stat()
    async with isolated_session_factory() as session:
        session.add(
            served_item(
                id=1,
                media_type=MediaType.MOVIE,
                title="Movie",
                folder_path=str(movie_dir),
                server_item_id="plex-1",
            )
        )
        await session.flush()
        session.add(
            DownloadJob(
                id="job-art",
                media_item_id=1,
                job_type=JobType.ART,
                art_type=ArtType.POSTER,
                target_url="https://images.test/poster.jpg",
                created_at=datetime(2026, 1, 1, tzinfo=UTC),
            )
        )
        await session.commit()

    queue, runner = _download_manager(
        publisher,
        provider=provider,
        image_workers=image_workers,
        youtube_resolver=unused(YouTubeResolver),
        app_config=app_config,
        database=database,
    )
    with queue.watch() as watch:
        watch.tracking("Movie (poster)")("job-art")
        await runner.process_job("job-art")
        watch.close()
        settled = [outcome async for outcome in watch.stream()]

    assert settled == [DownloadOutcome("Movie (poster)", None, unchanged=identical)]
    after = poster.stat()
    assert poster.read_bytes() == downloaded
    assert (after.st_ino == before.st_ino) is identical
    assert provider.refreshed == ([] if identical else [("plex-1", ("poster",))])
    [completed] = [
        payload
        for event, payload in publisher.events
        if event == "download.completed" and is_object(payload)
    ]
    assert completed["unchanged"] is identical

    async with isolated_session_factory() as session:
        item = await session.get(MediaItem, 1)
        assert item is not None
        slot = read_asset(item, ServerAsset.POSTER)
    assert slot.url == "https://images.test/poster.jpg"
    assert file_hash_of(slot) == compute_bytes_hash(downloaded)
    assert (file_of(slot).file_mtime_ns, file_of(slot).file_size) == (
        after.st_mtime_ns,
        after.st_size,
    )


async def test_process_art_job_allows_trusted_private_media_server_url(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    isolated_session_factory: async_sessionmaker[AsyncSession],
    *,
    app_config: Settings,
    database: Database,
) -> None:
    configure(app_config, type=ServerType.PLEX)
    configure(app_config, url="http://127.0.0.1:32400")
    configure(app_config, verify_tls=False)
    provider = RefreshingProvider(headers={"X-Plex-Token": "server-token"})
    publisher = RecordingPublisher()
    image_workers = ImageWorkers(app_config.IMAGE_WORKERS)
    fetches: list[dict[str, Any]] = []
    image_clients = StaticImageClients()

    async def fake_private_url(_url: str) -> bool:
        return True

    async def fake_fetch_image(
        url: str,
        _client: httpx2.AsyncClient,
        *,
        on_progress: Any,
        **kwargs: Any,
    ) -> FetchedImage:
        fetches.append(
            {"url": url, "reports_progress": on_progress is not None, **kwargs}
        )
        return FetchedImage(_jpeg_bytes(), "image/jpeg")

    async def fake_phash(_data: bytes) -> str:
        return "2" * PHASH_HEX_LENGTH

    monkeypatch.setattr(art_module, "is_private_url", fake_private_url)
    monkeypatch.setattr(art_module, "fetch_image", fake_fetch_image)
    monkeypatch.setattr(image_workers, "compute_from_bytes", fake_phash)

    movie_dir = tmp_path / "Movie"
    movie_dir.mkdir()
    target_url = (
        "http://127.0.0.1:32400/library/metadata/1/thumb"
        "?X-Plex-Token=browser-token&tag=poster"
    )
    async with isolated_session_factory() as session:
        item = served_item(
            id=1,
            media_type=MediaType.MOVIE,
            title="Movie",
            folder_path=str(movie_dir),
            server_item_id="plex-1",
        )
        session.add(item)
        await session.flush()
        session.add(
            DownloadJob(
                id="job-art",
                media_item_id=1,
                job_type=JobType.ART,
                art_type=ArtType.POSTER,
                target_url=target_url,
                created_at=datetime(2026, 1, 1, tzinfo=UTC),
            )
        )
        await session.commit()

    runner = _download_manager(
        publisher,
        provider=provider,
        image_workers=image_workers,
        youtube_resolver=unused(YouTubeResolver),
        image_clients=image_clients,
        app_config=app_config,
        database=database,
    ).runner
    await runner.process_job("job-art")

    async with isolated_session_factory() as session:
        item = await session.get(MediaItem, 1)
        assert item is not None

    clean_url = "http://127.0.0.1:32400/library/metadata/1/thumb?tag=poster"
    assert image_clients.requested_urls == [clean_url]
    assert provider.download_header_urls == [clean_url]
    assert fetches == [
        {
            "url": clean_url,
            "reports_progress": True,
            "allow_private": True,
            "headers": {"X-Plex-Token": "server-token"},
            # The art lane's workers bound its downloads, not the shared gate.
            "transfer_slots": None,
            "rate_limit_retries": RATE_LIMIT_RETRIES,
        }
    ]
    # Trusted private media-server URLs are not persisted as the stored URL
    poster = read_asset(item, ServerAsset.POSTER)
    assert poster.url is None
    assert file_hash_of(poster)


async def test_process_art_job_blocks_untrusted_private_url(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    app_config: Settings,
    database: Database,
) -> None:
    provider = RefreshingProvider()
    image_workers = ImageWorkers(app_config.IMAGE_WORKERS)

    async def fake_private_url(_url: str) -> bool:
        return True

    monkeypatch.setattr(art_module, "is_private_url", fake_private_url)
    movie_dir = tmp_path / "Movie"
    movie_dir.mkdir()
    item = MediaItem(
        id=1,
        media_type=MediaType.MOVIE,
        title="Movie",
        folder_path=str(movie_dir),
    )
    job = DownloadJob(
        id="job-art",
        media_item_id=1,
        job_type=JobType.ART,
        art_type=ArtType.POSTER,
        target_url="http://10.0.0.10/poster.jpg",
        created_at=datetime(2026, 1, 1, tzinfo=UTC),
    )
    handler = DownloadArtHandler(
        provider_registry=NoopProviderRegistry(provider),
        asset_storage=AssetStorage(app_config=app_config),
        image_cache=make_image_cache(app_config),
        image_workers=image_workers,
        image_clients=cast("Any", StaticImageClients()),
        app_config=app_config,
        database=database,
    )

    with pytest.raises(DownloadError, match="private address"):
        await handler.download(job, item, _noop_progress)


@pytest.mark.parametrize(
    ("failure", "message"),
    [
        (
            RateLimitedError(
                "tpdb.test is rate limiting requests; pausing them for 60s"
            ),
            "tpdb.test is rate limiting requests; pausing them for 60s",
        ),
        (
            ImageHostUnreachableError("Could not reach tpdb.test: Connection refused"),
            "Could not reach tpdb.test: Connection refused",
        ),
    ],
)
async def test_art_download_failures_say_why(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    failure: Exception,
    message: str,
    *,
    app_config: Settings,
    database: Database,
) -> None:
    async def public_url(_url: str) -> bool:
        return False

    async def fail(*_args: object, **_kwargs: object) -> FetchedImage:
        raise failure

    monkeypatch.setattr(art_module, "is_private_url", public_url)
    monkeypatch.setattr(art_module, "fetch_image", fail)
    movie_dir = tmp_path / "Movie"
    movie_dir.mkdir()
    item = MediaItem(
        id=1, media_type=MediaType.MOVIE, title="Movie", folder_path=str(movie_dir)
    )
    job = DownloadJob(
        id="job-art",
        media_item_id=1,
        job_type=JobType.ART,
        art_type=ArtType.POSTER,
        target_url="https://tpdb.test/poster.jpg",
        created_at=datetime(2026, 1, 1, tzinfo=UTC),
    )
    handler = DownloadArtHandler(
        provider_registry=NoopProviderRegistry(RefreshingProvider()),
        asset_storage=AssetStorage(app_config=app_config),
        image_cache=make_image_cache(app_config),
        image_workers=ImageWorkers(app_config.IMAGE_WORKERS),
        image_clients=cast("Any", StaticImageClients()),
        app_config=app_config,
        database=database,
    )

    with pytest.raises(type(failure)) as exc:
        await handler.download(job, item, _noop_progress)
    assert str(exc.value) == message


async def test_process_season_poster_job_updates_asset_and_parent_aggregates(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    isolated_session_factory: async_sessionmaker[AsyncSession],
    *,
    app_config: Settings,
    database: Database,
) -> None:
    provider = RefreshingProvider()
    publisher = RecordingPublisher()
    image_workers = ImageWorkers(app_config.IMAGE_WORKERS)

    async def fake_private_url(_url: str) -> bool:
        return False

    async def fake_fetch_image(
        _url: str, _client: httpx2.AsyncClient, **_kwargs: object
    ) -> FetchedImage:
        return FetchedImage(_jpeg_bytes(), "image/jpeg")

    async def fake_phash(_data: bytes) -> str:
        return "1" * PHASH_HEX_LENGTH

    monkeypatch.setattr(art_module, "is_private_url", fake_private_url)
    monkeypatch.setattr(art_module, "fetch_image", fake_fetch_image)
    monkeypatch.setattr(image_workers, "compute_from_bytes", fake_phash)

    show_dir = tmp_path / "Show"
    show_dir.mkdir()
    async with isolated_session_factory() as session:
        item = served_item(
            id=1,
            media_type=MediaType.SHOW,
            title="Show",
            folder_path=str(show_dir),
            server_item_id="plex-show",
        )
        session.add(item)
        await session.flush()
        season = Season(
            id=10,
            media_item_id=1,
            season_num=1,
            episode_count=8,
        )
        session.add(season)
        await session.flush()
        session.add(
            DownloadJob(
                id="job-season-poster",
                media_item_id=1,
                job_type=JobType.ART,
                art_type=ArtType.SEASON_POSTER,
                season_id=10,
                target_url="https://images.test/season-1.jpg",
                created_at=datetime(2026, 1, 1, tzinfo=UTC),
            )
        )
        await session.commit()

    runner = _download_manager(
        publisher,
        provider=provider,
        image_workers=image_workers,
        youtube_resolver=unused(YouTubeResolver),
        app_config=app_config,
        database=database,
    ).runner
    await runner.process_job("job-season-poster")

    async with isolated_session_factory() as session:
        item = await session.get(MediaItem, 1)
        season = await session.get(Season, 10)
        assert item is not None
        assert season is not None

    season_poster = read_asset(season, ServerAsset.SEASON_POSTER)
    assert file_hash_of(season_poster)
    assert file_of(season_poster).fingerprint == "1" * PHASH_HEX_LENGTH
    # A season poster is not the show's, so the show unlocks nothing.
    assert provider.refreshed == [("plex-show", ())]
    assert [event for event, _ in publisher.events] == [
        "download.started",
        "download.progress",
        "download.progress",
        "download.progress",
        "download.completed",
        "library.item.upserted",
    ]


async def test_process_theme_job_writes_theme_and_updates_item(
    tmp_path: Path,
    isolated_session_factory: async_sessionmaker[AsyncSession],
    *,
    app_config: Settings,
    database: Database,
) -> None:
    provider = RefreshingProvider()
    publisher = RecordingPublisher()
    levelled: list[bool] = []

    class FakeYoutubeResolver:
        async def download_audio(
            self,
            youtube_id: str,
            min_duration: int = 30,
            max_duration: int = 300,
            progress_callback: ProgressCallback | None = None,
            *,
            normalize_loudness: bool,
        ) -> ThemeAudio:
            _ = youtube_id, min_duration, max_duration, progress_callback
            levelled.append(normalize_loudness)
            return ThemeAudio(
                audio_bytes=b"mp3",
                title="Theme",
                duration=120,
                fingerprint="audio-fp",
            )

    movie_dir = tmp_path / "Movie"
    movie_dir.mkdir()
    async with isolated_session_factory() as session:
        item = served_item(
            id=1,
            media_type=MediaType.MOVIE,
            title="Movie",
            folder_path=str(movie_dir),
            server_item_id="plex-1",
        )
        session.add(item)
        session.add(AppSettings(normalize_theme_loudness=False))
        await session.flush()
        session.add(
            DownloadJob(
                id="job-theme",
                media_item_id=1,
                job_type=JobType.THEME,
                target_url="abcDEF123_4",
                created_at=datetime(2026, 1, 1, tzinfo=UTC),
            )
        )
        theme_of(item).provenance_cleared = True
        await session.commit()

    runner = _download_manager(
        publisher,
        provider=provider,
        image_workers=ImageWorkers(app_config.IMAGE_WORKERS),
        youtube_resolver=cast("Any", FakeYoutubeResolver()),
        app_config=app_config,
        database=database,
    ).runner
    await runner.process_job("job-theme")

    async with isolated_session_factory() as session:
        job = await session.get(DownloadJob, "job-theme")
        item = await session.get(MediaItem, 1)
        assert item is not None

    assert job is not None
    assert job.status == "done"
    assert levelled == [False]
    assert theme_of(item).youtube_id == "abcDEF123_4"
    assert theme_of(item).youtube_title == "Theme"
    assert theme_of(item).youtube_duration == 120
    assert theme_file_hash(item) is not None
    assert file_of(theme_of(item)).fingerprint == "audio-fp"
    assert theme_of(item).provenance_cleared is False
    assert theme_of(item).youtube_id_source == "download"
    assert (movie_dir / "theme.mp3").read_bytes() == b"mp3"
    assert provider.refreshed == [("plex-1", ("theme",))]
    assert [event for event, _ in publisher.events] == [
        "download.started",
        "download.completed",
        "library.item.upserted",
    ]


async def test_snapshot_events_restore_every_persisted_active_download(
    isolated_session_factory: async_sessionmaker[AsyncSession],
    *,
    database: Database,
) -> None:
    async with isolated_session_factory() as session:
        item = MediaItem(id=1, media_type=MediaType.MOVIE, title="Movie")
        session.add(item)
        await session.flush()
        session.add(
            DownloadJob(
                id="queued",
                media_item_id=1,
                job_type=JobType.ART,
                art_type=ArtType.POSTER,
                status=JobStatus.PENDING,
                created_at=datetime(2026, 1, 1, tzinfo=UTC),
            )
        )
        await session.commit()

    event_publisher = DownloadEventPublisher(RecordingPublisher())
    queue = DownloadQueue(events=event_publisher, database=database)
    event_publisher.remember_job_event(
        DownloadJobEvent.model_validate(
            {
                "job": {
                    "kind": "download",
                    "status": "progress",
                    "id": "active",
                    "target": {
                        "target_type": "item",
                        "media_item_id": 2,
                        "job_type": "theme",
                    },
                },
                "percent": 50,
                "stage": "downloading",
            }
        )
    )

    snapshots = {event.job.id: event for event in await queue.snapshot_events()}

    # Queued rows are part of the snapshot; unpersisted progress cannot resurrect jobs.
    assert list(snapshots) == ["queued"]
    assert snapshots["queued"].job.status == "pending"


async def test_another_writer_can_commit_while_a_download_is_in_flight(
    tmp_path: Path,
    isolated_session_factory: async_sessionmaker[AsyncSession],
    *,
    app_config: Settings,
    database: Database,
) -> None:
    """A download must not hold the write lock while it downloads.

    SQLite has one write lock for the whole application. A theme job is a
    YouTube download and an ffmpeg transcode; while that ran inside the job's
    transaction, every other writer - a sync batch, a settings save - queued
    behind it, and the ones that ran out of patience reported "database is
    locked". This asserts the shape that prevents it: mid-download, an
    unrelated writer still gets through.
    """
    publisher = RecordingPublisher()
    provider = RefreshingProvider()

    class WritingResolver:
        """Stands in for yt-dlp, and writes to the database while it works."""

        async def download_audio(
            self,
            youtube_id: str,
            min_duration: int = 30,
            max_duration: int = 300,
            progress_callback: ProgressCallback | None = None,
            *,
            normalize_loudness: bool = False,
        ) -> ThemeAudio:
            _ = youtube_id, min_duration, max_duration, progress_callback
            _ = normalize_loudness
            async with database.write_session() as session:
                session.add(
                    SavedSchedule(
                        kind=ScheduleKind.BACKUP,
                        name="wrote-mid-download",
                        enabled=True,
                        cron_expression="0 * * * *",
                        created_at=datetime(2026, 1, 1, tzinfo=UTC),
                        updated_at=datetime(2026, 1, 1, tzinfo=UTC),
                    )
                )
            return ThemeAudio(audio_bytes=b"mp3", title="Theme", duration=120)

    movie_dir = tmp_path / "Movie"
    movie_dir.mkdir()
    async with isolated_session_factory() as session:
        session.add(
            MediaItem(
                id=1,
                media_type=MediaType.MOVIE,
                title="Movie",
                folder_path=str(movie_dir),
            )
        )
        await session.flush()
        session.add(
            DownloadJob(
                id="job-theme",
                media_item_id=1,
                job_type=JobType.THEME,
                target_url="abcDEF123_4",
                created_at=datetime(2026, 1, 1, tzinfo=UTC),
            )
        )
        await session.commit()

    runner = _download_manager(
        publisher,
        provider=provider,
        image_workers=ImageWorkers(app_config.IMAGE_WORKERS),
        youtube_resolver=cast("Any", WritingResolver()),
        app_config=app_config,
        database=database,
    ).runner
    await runner.process_job("job-theme")

    async with isolated_session_factory() as session:
        names = list((await session.exec(select(SavedSchedule.name))).all())
        job = await session.get(DownloadJob, "job-theme")

    assert names == ["wrote-mid-download"]
    assert job is not None
    assert job.status == "done"


async def test_process_job_settles_the_watch_for_a_job_that_never_ran(
    *,
    app_config: Settings,
    database: Database,
) -> None:
    """A run waiting on a job that has gone must not wait for it forever."""
    queue, runner = _download_manager(
        RecordingPublisher(),
        provider=RefreshingProvider(),
        image_workers=ImageWorkers(app_config.IMAGE_WORKERS),
        youtube_resolver=unused(YouTubeResolver),
        app_config=app_config,
        database=database,
    )

    with queue.watch() as watch:
        watch.tracking("Movie (poster)")("job-gone")
        await runner.process_job("job-gone")
        watch.close()
        settled = [outcome async for outcome in watch.stream()]

    assert settled == [DownloadOutcome("Movie (poster)", "the download did not run")]


async def test_cancel_jobs_marks_pending_jobs_cancelled_and_settles_watch(
    *,
    app_config: Settings,
    database: Database,
    isolated_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """Cancelling queued jobs marks them CANCELLED and settles any active watch."""
    async with isolated_session_factory() as session:
        session.add(
            MediaItem(
                id=1,
                media_type=MediaType.MOVIE,
                title="Movie",
                folder_path="/path/to/movie",
            )
        )
        await session.flush()
        session.add(
            DownloadJob(
                id="job-pending-1",
                media_item_id=1,
                job_type=JobType.THEME,
                target_url="abcDEF123_4",
                status=JobStatus.PENDING,
                created_at=datetime(2026, 1, 1, tzinfo=UTC),
            )
        )
        await session.commit()

    publisher = RecordingPublisher()
    queue = _download_manager(
        publisher,
        provider=RefreshingProvider(),
        image_workers=ImageWorkers(app_config.IMAGE_WORKERS),
        youtube_resolver=unused(YouTubeResolver),
        app_config=app_config,
        database=database,
    ).queue

    with queue.watch() as watch:
        watch.tracking("Movie (theme)")("job-pending-1")
        await queue.cancel_watch(watch)
        watch.close()
        settled = [outcome async for outcome in watch.stream()]

    assert settled == [
        DownloadOutcome("Movie (theme)", "the download was cancelled", cancelled=True)
    ]

    async with isolated_session_factory() as session:
        stored = await session.get(DownloadJob, "job-pending-1")

    assert stored is not None
    assert stored.status == JobStatus.CANCELLED
    assert stored.completed_at is not None
    assert [event for event, _ in publisher.events] == ["download.cancelled"]


@pytest.mark.parametrize("shutdown", [False, True])
async def test_cancel_jobs_cancels_running_task(
    *,
    shutdown: bool,
    app_config: Settings,
    database: Database,
    isolated_session_factory: async_sessionmaker[AsyncSession],
    tmp_path: Path,
) -> None:
    """Shutdown retains an interrupted request while user cancellation ends it."""
    movie_dir = tmp_path / "Movie"
    movie_dir.mkdir()

    async with isolated_session_factory() as session:
        session.add(
            MediaItem(
                id=1,
                media_type=MediaType.MOVIE,
                title="Movie",
                folder_path=str(movie_dir),
            )
        )
        await session.flush()
        await session.commit()

    download_started = asyncio.Event()
    download_stopped = asyncio.Event()

    class HangingResolver:
        async def download_audio(self, **_kwargs: Any) -> Any:
            download_started.set()
            try:
                await asyncio.Event().wait()
            finally:
                download_stopped.set()

    publisher = RecordingPublisher()
    queue, runner = _download_manager(
        publisher,
        provider=RefreshingProvider(),
        image_workers=ImageWorkers(app_config.IMAGE_WORKERS),
        youtube_resolver=cast("YouTubeResolver", HangingResolver()),
        app_config=app_config,
        database=database,
    )

    await runner.start()
    try:
        with queue.watch() as watch:
            async with database.write_session() as session:
                job_id, _ = await queue.queue_job(
                    session,
                    JobTarget.theme(1, "abcDEF123_4"),
                )
            watch.tracking("Movie (theme)")(job_id)
            await queue.committed(session)
            async with asyncio.timeout(2):
                await download_started.wait()
                if shutdown:
                    await runner.stop()
                else:
                    await queue.cancel_watch(watch)
                    await queue.cancel_jobs([job_id])

            assert download_stopped.is_set()
            if not shutdown:
                assert runner.healthy

            watch.close()
            settled = [outcome async for outcome in watch.stream()]

        expected = [
            DownloadOutcome(
                "Movie (theme)", "the download was cancelled", cancelled=True
            )
        ]
        assert settled == expected

        async with isolated_session_factory() as session:
            stored = await session.get(DownloadJob, job_id)

        assert stored is not None
        assert stored.status is JobStatus.CANCELLED
        events = [event for event, _ in publisher.events]
        assert events.count("download.cancelled") == 1
    finally:
        await runner.stop()


@pytest.mark.parametrize("job_type", [JobType.ART, JobType.THEME])
@pytest.mark.parametrize("shutdown", [False, True])
@pytest.mark.parametrize(
    ("write_fails", "after_write"), [(False, False), (False, True), (True, False)]
)
async def test_stop_during_file_write_finishes_file_and_metadata(
    job_type: JobType,
    shutdown: bool,
    write_fails: bool,
    after_write: bool,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    isolated_session_factory: async_sessionmaker[AsyncSession],
    *,
    app_config: Settings,
    database: Database,
) -> None:
    """Stop waits for an in-flight atomic save, including repeated shutdown."""
    folder = tmp_path / "Movie"
    folder.mkdir()
    target = folder / ("poster.jpg" if job_type is JobType.ART else "theme.mp3")
    target.write_bytes(b"old asset")
    data = _jpeg_bytes() if job_type is JobType.ART else b"complete audio"
    async with isolated_session_factory() as session:
        session.add(
            MediaItem(
                id=1, media_type=MediaType.MOVIE, title="Movie", folder_path=str(folder)
            )
        )
        await session.flush()
        await session.commit()

    async def public_url(_url: str) -> bool:
        return False

    async def fetch_image(
        _url: str, _client: httpx2.AsyncClient, **_kwargs: object
    ) -> FetchedImage:
        return FetchedImage(data, "image/jpeg")

    class Resolver:
        async def download_audio(self, **_kwargs: Any) -> ThemeAudio:
            return ThemeAudio(audio_bytes=data, title="Theme", duration=60)

    monkeypatch.setattr(art_module, "is_private_url", public_url)
    monkeypatch.setattr(art_module, "fetch_image", fetch_image)
    write_started = asyncio.Event()
    write_finished = asyncio.Event()
    release_write = threading.Event()
    loop = asyncio.get_running_loop()
    original_write = media_files.write_file

    def blocked_write(
        path: str,
        content: bytes,
        root: str,
        *,
        file_hash: str | None = None,
    ) -> StoredFile:
        loop.call_soon_threadsafe(write_started.set)
        if not release_write.wait(5):
            raise TimeoutError("test did not release the writer")
        if write_fails:
            raise OSError("disk unavailable")
        stored = original_write(path, content, root, file_hash=file_hash)
        loop.call_soon_threadsafe(write_finished.set)
        return stored

    monkeypatch.setattr(media_files, "write_file", blocked_write)
    publisher = RecordingPublisher()
    queue, runner = _download_manager(
        publisher,
        provider=RefreshingProvider(),
        image_workers=ImageWorkers(app_config.IMAGE_WORKERS),
        youtube_resolver=cast("YouTubeResolver", Resolver()),
        app_config=app_config,
        database=database,
    )
    stops: list[asyncio.Task[None]] = []
    database_lock = AsyncExitStack()
    try:
        with queue.watch() as watch:
            await runner.start()
            async with database.write_session() as session:
                job_id, _ = await queue.queue_job(
                    session,
                    JobTarget.art(1, ArtType.POSTER, "https://images.test/poster.jpg")
                    if job_type is JobType.ART
                    else JobTarget.theme(1, "abcDEF123_4"),
                )
            watch.tracking("Movie")(job_id)
            await queue.committed(session)
            async with asyncio.timeout(5):
                await write_started.wait()
                if after_write:
                    await database_lock.enter_async_context(database.write_lock)
                    release_write.set()
                    await write_finished.wait()
                for _ in range(2 if shutdown else 1):
                    requested = asyncio.Event()

                    async def stop(requested: asyncio.Event) -> None:
                        requested.set()
                        if shutdown:
                            await runner.stop()
                        else:
                            await queue.cancel_watch(watch)

                    task = asyncio.create_task(stop(requested))
                    stops.append(task)
                    await requested.wait()
                    assert not task.done()
                assert target.read_bytes() == (data if after_write else b"old asset")
                release_write.set()
                await database_lock.aclose()
                await asyncio.gather(*stops)
                watch.close()
                outcomes = [outcome async for outcome in watch.stream()]

        assert len(outcomes) == 1
        assert bool(outcomes[0].error) is write_fails
        assert target.read_bytes() == (b"old asset" if write_fails else data)
        assert not list(folder.glob("*.tmp"))
        async with isolated_session_factory() as session:
            stored_job = await session.get(DownloadJob, job_id)
            item = await session.get(MediaItem, 1)
            assert stored_job is not None
            assert stored_job.status is (
                JobStatus.FAILED if write_fails else JobStatus.DONE
            )
            assert item is not None
            if job_type is JobType.ART:
                assert (
                    file_hash_of(read_asset(item, ServerAsset.POSTER)) is not None
                ) is not write_fails
            else:
                assert (theme_file_hash(item) is not None) is not write_fails
                assert theme_of(item).youtube_id == (
                    None if write_fails else "abcDEF123_4"
                )
        events = [event for event, _ in publisher.events]
        assert events.count("download.completed") == int(not write_fails)
        assert events.count("download.failed") == int(write_fails)
        assert "download.cancelled" not in events
    finally:
        release_write.set()
        await database_lock.aclose()
        await asyncio.gather(*stops, return_exceptions=True)
        await runner.stop()


async def test_idle_workers_sleep_without_claiming_or_delaying_shutdown(
    monkeypatch: pytest.MonkeyPatch,
    *,
    app_config: Settings,
    database: Database,
) -> None:
    claim = AsyncMock()
    monkeypatch.setattr(DownloadJobRepository, "claim_pending", claim)
    runner = _download_manager(
        RecordingPublisher(),
        provider=RefreshingProvider(),
        image_workers=ImageWorkers(app_config.IMAGE_WORKERS),
        youtube_resolver=unused(YouTubeResolver),
        app_config=app_config,
        database=database,
    ).runner
    await runner.start()
    try:
        await asyncio.sleep(0)
        claim.assert_not_awaited()
        await asyncio.wait_for(runner.stop(), timeout=HANG_GUARD)
        assert not runner.healthy
    finally:
        await runner.stop()


async def test_a_job_a_request_queues_goes_first_and_is_waited_on(
    monkeypatch: pytest.MonkeyPatch,
    *,
    app_config: Settings,
    database: Database,
) -> None:
    queue, runner = _download_manager(
        RecordingPublisher(),
        provider=RefreshingProvider(),
        image_workers=ImageWorkers(app_config.IMAGE_WORKERS),
        youtube_resolver=unused(YouTubeResolver),
        app_config=app_config,
        database=database,
    )
    ran: list[tuple[str, bool]] = []
    both_ran = asyncio.Event()

    async def run_job(job_id: str) -> None:
        ran.append((job_id, someone_waits()))
        if len(ran) == 2:
            both_ran.set()

    monkeypatch.setattr(runner, "_run_job", run_job)
    await runner.start()
    try:
        async with database.write_session() as session:
            session.add_all(
                MediaItem(
                    id=item_id, media_type=MediaType.MOVIE, title=f"Movie {item_id}"
                )
                for item_id in (1, 2)
            )
            await session.flush()
            queued, _ = await queue.queue_job(
                session,
                JobTarget.art(1, ArtType.POSTER, "https://images.test/run.jpg"),
            )
            with waited_on():
                chosen, _ = await queue.queue_job(
                    session,
                    JobTarget.art(2, ArtType.POSTER, "https://images.test/chosen.jpg"),
                )
        await queue.committed(session)
        await asyncio.wait_for(both_ran.wait(), timeout=HANG_GUARD)
    finally:
        await runner.stop()

    assert ran == [(chosen, True), (queued, False)]


async def test_the_snapshot_lists_active_jobs_in_queue_order(
    isolated_session_factory: async_sessionmaker[AsyncSession],
    *,
    app_config: Settings,
    database: Database,
) -> None:
    async with isolated_session_factory() as session:
        session.add_all(
            MediaItem(id=item_id, media_type=MediaType.MOVIE, title=f"Movie {item_id}")
            for item_id in (1, 2, 3, 4)
        )
        await session.flush()
        session.add_all(
            DownloadJob(
                id=job_id,
                media_item_id=item_id,
                job_type=JobType.ART,
                art_type=ArtType.POSTER,
                status=status,
                created_at=datetime(2026, 1, 1, minute=minute, tzinfo=UTC),
            )
            for job_id, item_id, minute, status in (
                ("c", 3, 1, JobStatus.RUNNING),
                ("a", 1, 3, JobStatus.PENDING),
                ("d", 4, 0, JobStatus.DONE),
                ("b", 2, 2, JobStatus.PENDING),
            )
        )
        await session.commit()
    queue = _download_manager(
        RecordingPublisher(),
        provider=RefreshingProvider(),
        image_workers=ImageWorkers(app_config.IMAGE_WORKERS),
        youtube_resolver=unused(YouTubeResolver),
        app_config=app_config,
        database=database,
    ).queue

    assert [
        (event.job.id, event.job.target.title)
        for event in await queue.snapshot_events()
    ] == [("c", "Movie 3"), ("b", "Movie 2"), ("a", "Movie 1")]


async def test_art_download_from_a_down_media_server_gives_its_reason(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    app_config: Settings,
    database: Database,
) -> None:
    async def fail(*_args: object, **_kwargs: object) -> FetchedImage:
        raise ImageHostUnreachableError("Connection refused")

    monkeypatch.setattr(art_module, "fetch_image", fail)
    movie_dir = tmp_path / "Movie"
    movie_dir.mkdir()
    item = MediaItem(
        id=1, media_type=MediaType.MOVIE, title="Movie", folder_path=str(movie_dir)
    )
    job = DownloadJob(
        id="job-art",
        media_item_id=1,
        job_type=JobType.ART,
        art_type=ArtType.POSTER,
        target_url=f"{server_of(app_config).url}/library/metadata/1/thumb",
        created_at=datetime(2026, 1, 1, tzinfo=UTC),
    )
    provider = RefreshingProvider()
    registry = NoopProviderRegistry(provider)
    registry.get(TEST_SERVER_ID).health.record(
        MediaServerState.UNREACHABLE, "Plex is not answering"
    )
    handler = DownloadArtHandler(
        provider_registry=registry,
        asset_storage=AssetStorage(app_config=app_config),
        image_cache=make_image_cache(app_config),
        image_workers=ImageWorkers(app_config.IMAGE_WORKERS),
        image_clients=cast("Any", StaticImageClients()),
        app_config=app_config,
        database=database,
    )

    with pytest.raises(DownloadError, match=r"^Plex is not answering$"):
        await handler.download(job, item, _noop_progress)


def test_download_targets_name_their_source() -> None:
    art = DownloadJob(
        id="a",
        media_item_id=1,
        job_type=JobType.ART,
        art_type=ArtType.POSTER,
        target_url="https://image.tmdb.org/t/p/original/a.jpg",
        created_at=datetime(2026, 1, 1, tzinfo=UTC),
    )
    theme = DownloadJob(
        id="t",
        media_item_id=1,
        job_type=JobType.THEME,
        target_url="abcdefghijk",
        created_at=datetime(2026, 1, 1, tzinfo=UTC),
    )
    assert job_target(art, "Alien")["source"] == "TMDB"
    assert job_target(theme, "Alien")["source"] == "YouTube"


def _art_job(**fields: Any) -> DownloadJob:
    return DownloadJob(
        id="job",
        media_item_id=1,
        job_type=JobType.ART,
        created_at=datetime(2026, 1, 1, tzinfo=UTC),
        **fields,
    )


async def test_an_art_job_that_cannot_run_says_why(
    tmp_path: Path, app_config: Settings, database: Database
) -> None:
    show = MediaItem(
        id=1, media_type=MediaType.SHOW, title="Show", folder_path=str(tmp_path)
    )
    async with database.write_session() as session:
        session.add(show)
    handler = DownloadArtHandler(
        provider_registry=NoopProviderRegistry(RefreshingProvider()),
        asset_storage=AssetStorage(app_config=app_config),
        image_cache=make_image_cache(app_config),
        image_workers=ImageWorkers(app_config.IMAGE_WORKERS),
        image_clients=cast("Any", StaticImageClients()),
        app_config=app_config,
        database=database,
    )

    for job, reason in (
        (_art_job(), "No art type specified"),
        (_art_job(art_type=ArtType.POSTER), "No artwork source specified"),
        (_art_job(art_type=ArtType.POSTER, upload_hash="gone"), "no longer kept"),
        (_art_job(art_type=ArtType.SEASON_POSTER, season_id=5), "Season not found"),
    ):
        with pytest.raises(DownloadError, match=reason):
            await handler.download(job, show, _noop_progress)
    image = PreparedDownload(
        data=b"",
        file_hash="hash",
        extension=".jpg",
        result=DownloadedArt(
            art_type=ArtType.SEASON_POSTER,
            season_id=5,
            url=None,
            fingerprint=None,
            width=None,
            height=None,
        ),
    )
    with pytest.raises(DownloadError, match="No art type specified"):
        await handler.target(_art_job(), show, image, ())
    async with database.read_session() as session:
        with pytest.raises(DownloadError, match="Season not found"):
            await image.result.record(session, show, StoredFile("hash", 1, 1))


async def test_a_theme_job_needs_a_video(
    app_config: Settings, database: Database
) -> None:
    handler = DownloadThemeHandler(
        asset_storage=AssetStorage(app_config=app_config),
        youtube_resolver=unused(YouTubeResolver),
        database=database,
    )

    with pytest.raises(DownloadError, match="No YouTube ID specified"):
        await handler.download_youtube(None)


async def test_a_title_gone_before_its_choices_are_fetched_queues_nothing(
    database: Database,
) -> None:
    queued = await queue_saved_selection_downloads(
        5, youtube_id=None, downloads=unused(DownloadQueue), database=database
    )

    assert queued == 0
