"""How the download workers fetch, store, record and announce a download."""

lazy import asyncio
lazy import threading
lazy from collections.abc import AsyncGenerator, Awaitable, Callable, Collection
lazy from contextlib import asynccontextmanager
lazy from functools import partial
lazy from pathlib import Path
lazy from typing import Any, override
lazy from unittest.mock import AsyncMock

lazy import httpx2
lazy import pytest
lazy from sqlmodel import select

lazy from overture.config import Settings
lazy from overture.db.ledger import read_asset
lazy from overture.db.models.media_collection import MediaCollection
lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.models.saved_schedule import SavedSchedule
lazy from overture.db.models.season import Season
lazy from overture.db.models.settings import AppSettings
lazy from overture.db.session import Database
lazy from overture.domain import (
    JobOutcome,
    MediaType,
    ScheduleKind,
    ServerAsset,
    ServerType,
)
lazy from overture.jobs.lifecycle import INTERRUPTED_MESSAGE
lazy from overture.media_servers.errors import MediaServerError
lazy from overture.media_servers.plex.provider import PlexProvider
lazy from overture.services.art.collection_art import CollectionArtService
lazy from overture.services.collection_policy.locks import (
    COLLECTIONS_LOCK,
    collection_lock,
)
lazy from overture.services.downloads.queue import Download, Ending, JobTarget
lazy from overture.services.downloads.selections import queue_saved_selection_downloads
lazy from overture.services.storage import media_files
lazy from overture.services.storage.assets import AssetStorage
lazy from overture.services.storage.content import Chosen, Content
lazy from overture.services.storage.media_files import StoredFile
lazy from overture.utils.failures import UNEXPECTED_FAILURE
lazy from overture.utils.hashing import compute_bytes_hash
lazy from overture.utils.progress import ProgressCallback
lazy from overture.utils.time import utc_now
lazy from overture.utils.waiting import someone_waits, waited_on
lazy from tests.helpers.collection_helpers import stored_collection
lazy from tests.helpers.factories import (
    file_hash_of,
    file_of,
    jpeg,
    theme_audio,
    theme_file_hash,
    theme_of,
)
lazy from tests.helpers.http_mock import RecordingMockTransport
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
    StaticImages,
    idle_downloads,
    make_downloads,
    static_images,
)
lazy from tests.helpers.waits import HANG_GUARD

POSTER = JobTarget(
    ServerAsset.POSTER, "https://images.test/poster.jpg", media_item_id=1
)
THEME = JobTarget(ServerAsset.THEME, "abcDEF123_4", media_item_id=1)
SAGA_THEME = JobTarget(ServerAsset.THEME, "abcDEF123_4", collection_id=1)

WRITTEN = Ending(JobOutcome.DOWNLOADED, "written to disk")
CANCELLED = Ending(JobOutcome.SKIPPED, "download cancelled")


def _failed(reason: str) -> Ending:
    return Ending(JobOutcome.ERROR, f"download failed: {reason}")


class RefreshingProvider:
    """A media server that records each title it is told to read again."""

    server_type = ServerType.PLEX

    def __init__(self) -> None:
        #: Each refreshed title, with the assets unlocked for it.
        self.refreshed: list[tuple[str, tuple[ServerAsset, ...]]] = []

    async def refresh_item(
        self, item_id: str, *, unlock: Collection[ServerAsset]
    ) -> None:
        self.refreshed.append((item_id, tuple(unlock)))

    def get_download_headers(self, _url: str) -> dict[str, str]:
        return {"X-Plex-Token": "server-token"}


class Themes:
    """Stands in for yt-dlp, which *meanwhile* runs beside."""

    def __init__(self, meanwhile: Callable[[], Awaitable[None]] | None = None) -> None:
        self.levelled: list[bool] = []
        self._meanwhile = meanwhile

    async def download_audio(
        self,
        *,
        youtube_id: str,
        min_duration: int,
        max_duration: int,
        progress_callback: ProgressCallback,
        normalize_loudness: bool,
    ) -> tuple[Content, str | None]:
        _ = youtube_id, min_duration, max_duration, progress_callback
        self.levelled.append(normalize_loudness)
        if self._meanwhile is not None:
            await self._meanwhile()
        return theme_audio(b"mp3", "audio", 60), "Theme"


class Hosts:
    """Image hosts that serve a red or a blue image, once a test lets them."""

    def __init__(self) -> None:
        self.asked = asyncio.Event()
        self.answer = asyncio.Event()

    def clients(self) -> StaticImages:
        async def serve(request: httpx2.Request) -> httpx2.Response:
            red = "red" in request.url.path
            if red:
                self.asked.set()
                await self.answer.wait()
            return httpx2.Response(
                200,
                content=jpeg("red" if red else "blue"),
                headers={"Content-Type": "image/jpeg"},
            )

        return StaticImages(httpx2.AsyncClient(transport=httpx2.MockTransport(serve)))


@pytest.fixture
def publisher() -> RecordingPublisher:
    return RecordingPublisher()


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    path = tmp_path / "Movie"
    path.mkdir()
    return path


@pytest.fixture
async def title(folder: Path, database: Database) -> None:
    """A movie on the media server, with a folder."""
    async with database.write_session() as session:
        session.add(
            served_item(
                id=1,
                media_type=MediaType.MOVIE,
                title="Movie",
                folder_path=str(folder),
                server_item_id="plex-1",
            )
        )


@pytest.fixture
async def saga(database: Database) -> None:
    async with database.write_session() as session:
        session.add(
            stored_collection(id=1, server_item_id="saga", media_type=MediaType.MOVIE)
        )


async def _title(database: Database) -> MediaItem:
    async with database.read_session() as session:
        return await session.get_one(MediaItem, 1)


@asynccontextmanager
async def _working(downloads: Downloads) -> AsyncGenerator[None]:
    """Run the queue's workers for the block."""
    await downloads.runner.start()
    try:
        async with asyncio.timeout(HANG_GUARD):
            yield
    finally:
        await downloads.runner.stop()


async def _ending(download: Download) -> Ending:
    await asyncio.wait([download.ended])
    return download.ended.result()


@pytest.fixture
def downloads_of(app_config: Settings, database: Database) -> Callable[..., Downloads]:
    return partial(make_downloads, app_config=app_config, database=database)


@pytest.mark.usefixtures("title")
@pytest.mark.parametrize("identical", [False, True])
async def test_art_is_written_only_when_its_bytes_differ(
    downloads_of: Callable[..., Downloads],
    folder: Path,
    publisher: RecordingPublisher,
    database: Database,
    *,
    identical: bool,
) -> None:
    image = jpeg()
    poster = folder / "poster.jpg"
    poster.write_bytes(image if identical else b"an older poster")
    before = poster.stat()
    provider = RefreshingProvider()
    downloads = downloads_of(publisher, provider=provider, images=static_images(image))

    download = await downloads.run(POSTER)

    assert download.ended.result() == (
        Ending(
            JobOutcome.DOWNLOADED,
            "download is identical to the local file; kept on disk",
        )
        if identical
        else WRITTEN
    )
    after = poster.stat()
    assert poster.read_bytes() == image
    assert (after.st_ino == before.st_ino) is identical
    slot = read_asset(await _title(database), ServerAsset.POSTER)
    assert slot.url == POSTER.source
    file = file_of(slot)
    assert (file.file_hash, file.file_mtime_ns, file.file_size) == (
        compute_bytes_hash(image),
        after.st_mtime_ns,
        after.st_size,
    )
    assert (file.width, file.height) == (4, 6)
    assert file.fingerprint
    assert provider.refreshed == (
        [] if identical else [("plex-1", (ServerAsset.POSTER,))]
    )
    assert publisher.names() == [
        "download.started",
        *["download.progress"] * 3,
        "library.item.upserted",
        "download.completed",
    ]
    [completed] = publisher.payloads("download.completed")
    assert completed["unchanged"] is identical


async def test_a_season_poster_is_the_seasons_own(
    downloads_of: Callable[..., Downloads],
    folder: Path,
    publisher: RecordingPublisher,
    database: Database,
) -> None:
    async with database.write_session() as session:
        session.add(
            served_item(
                id=1,
                media_type=MediaType.SHOW,
                title="Show",
                folder_path=str(folder),
                server_item_id="plex-1",
            )
        )
        await session.flush()
        session.add(Season(id=10, media_item_id=1, season_num=1, episode_count=8))
    provider = RefreshingProvider()
    downloads = downloads_of(publisher, provider=provider, images=static_images(jpeg()))

    await downloads.run(
        JobTarget(
            ServerAsset.SEASON_POSTER, POSTER.source, media_item_id=1, season_id=10
        )
    )

    async with database.read_session() as session:
        season = await session.get_one(Season, 10)
    assert file_hash_of(read_asset(season, ServerAsset.SEASON_POSTER))
    # The show is read again, and none of its own assets is unlocked.
    assert provider.refreshed == [("plex-1", ())]


@pytest.mark.usefixtures("title")
@pytest.mark.parametrize("policy", ["off", "theme", "art_and_theme"])
async def test_a_theme_is_recorded_and_may_complete_its_title(
    downloads_of: Callable[..., Downloads],
    folder: Path,
    publisher: RecordingPublisher,
    database: Database,
    policy: str,
) -> None:
    async with database.write_session() as session:
        session.add(
            AppSettings.model_validate(
                {"auto_unmonitor": policy, "normalize_theme_loudness": False}
            )
        )
    provider, themes = RefreshingProvider(), Themes()
    downloads = downloads_of(publisher, provider=provider, youtube_resolver=themes)

    download = await downloads.run(THEME)

    assert download.ended.result() == WRITTEN
    item = await _title(database)
    theme = theme_of(item)
    assert (theme.youtube_id, theme.youtube_title, theme.youtube_duration) == (
        "abcDEF123_4",
        "Theme",
        60,
    )
    assert theme.youtube_id_source == "download"
    assert file_of(theme).fingerprint == "audio"
    assert item.monitored is (policy != "theme")
    assert (folder / "theme.mp3").read_bytes() == b"mp3"
    assert provider.refreshed == [("plex-1", (ServerAsset.THEME,))]
    assert themes.levelled == [False]


@pytest.mark.usefixtures("title")
async def test_media_server_art_is_fetched_with_its_credentials_and_not_linked(
    downloads_of: Callable[..., Downloads],
    publisher: RecordingPublisher,
    app_config: Settings,
    database: Database,
) -> None:
    configure(app_config, type=ServerType.PLEX)
    configure(app_config, url="http://127.0.0.1:32400")
    transport = RecordingMockTransport(
        lambda _request: httpx2.Response(
            200, content=jpeg(), headers={"Content-Type": "image/jpeg"}
        )
    )
    registry = NoopProviderRegistry(RefreshingProvider())
    downloads = downloads_of(
        publisher,
        provider_registry=registry,
        images=StaticImages(httpx2.AsyncClient(transport=transport), registry),
    )

    await downloads.run(
        JobTarget(
            ServerAsset.POSTER,
            "http://127.0.0.1:32400/library/metadata/1/thumb"
            "?X-Plex-Token=browser-token&tag=poster",
            media_item_id=1,
        )
    )

    [request] = transport.requests
    assert str(request.url) == (
        "http://127.0.0.1:32400/library/metadata/1/thumb?tag=poster"
    )
    assert request.headers["X-Plex-Token"] == "server-token"
    poster = read_asset(await _title(database), ServerAsset.POSTER)
    assert poster.url is None
    assert file_hash_of(poster)


@pytest.mark.usefixtures("title")
@pytest.mark.parametrize(
    ("target", "reason"),
    [
        (
            JobTarget(ServerAsset.POSTER, "http://private.lan/a.jpg", media_item_id=1),
            "Private image URLs are not allowed",
        ),
        (POSTER, "images.test returned HTTP 503"),
        (
            JobTarget(ServerAsset.POSTER, "gone", media_item_id=1, uploaded=True),
            "The uploaded image is no longer kept; upload it again",
        ),
    ],
    ids=["private", "refused", "upload"],
)
async def test_a_download_that_fails_says_why(
    downloads_of: Callable[..., Downloads],
    publisher: RecordingPublisher,
    target: JobTarget,
    reason: str,
) -> None:
    downloads = downloads_of(
        publisher,
        provider=RefreshingProvider(),
        images=StaticImages(
            httpx2.AsyncClient(
                transport=httpx2.MockTransport(lambda _request: httpx2.Response(503))
            )
        ),
    )

    download = await downloads.run(target)

    assert download.ended.result() == _failed(reason)
    [failed] = publisher.payloads("download.failed")
    assert failed["error"] == reason


@pytest.mark.usefixtures("title")
async def test_a_defect_fails_the_download_and_the_next_one_still_runs(
    monkeypatch: pytest.MonkeyPatch,
    publisher: RecordingPublisher,
    app_config: Settings,
    database: Database,
) -> None:
    downloads = make_downloads(
        publisher,
        provider=RefreshingProvider(),
        youtube_resolver=Themes(),
        app_config=app_config.model_copy(update={"ART_DOWNLOAD_WORKERS": 1}),
        database=database,
    )
    monkeypatch.setattr(
        downloads.runner.art_handler,
        "fetch",
        AsyncMock(side_effect=RuntimeError("internal detail")),
    )

    assert not downloads.runner.healthy
    async with _working(downloads):
        endings = [await _ending(await downloads.add(POSTER)) for _ in range(2)]
        assert downloads.runner.healthy

    assert endings == [_failed(UNEXPECTED_FAILURE)] * 2


@pytest.mark.usefixtures("title")
async def test_another_writer_can_commit_while_a_download_is_in_flight(
    downloads_of: Callable[..., Downloads],
    publisher: RecordingPublisher,
    database: Database,
) -> None:
    """Fetching holds no transaction: SQLite has one write lock for everyone."""

    async def write() -> None:
        async with database.write_session() as session:
            session.add(
                SavedSchedule(
                    kind=ScheduleKind.BACKUP,
                    name="wrote-mid-download",
                    enabled=True,
                    cron_expression="0 * * * *",
                    created_at=utc_now(),
                    updated_at=utc_now(),
                )
            )

    downloads = downloads_of(
        publisher, provider=RefreshingProvider(), youtube_resolver=Themes(write)
    )

    async with asyncio.timeout(HANG_GUARD):
        download = await downloads.run(THEME)

    assert download.ended.result() == WRITTEN
    async with database.read_session() as session:
        assert (await session.exec(select(SavedSchedule.name))).all() == [
            "wrote-mid-download"
        ]


@pytest.mark.usefixtures("title")
async def test_the_newest_choice_stays_when_an_older_one_arrives_later(
    downloads_of: Callable[..., Downloads],
    folder: Path,
    publisher: RecordingPublisher,
    database: Database,
) -> None:
    hosts = Hosts()
    downloads = downloads_of(
        publisher, provider=RefreshingProvider(), images=hosts.clients()
    )
    newest = JobTarget(
        ServerAsset.POSTER, "https://images.test/blue.jpg", media_item_id=1
    )

    async with _working(downloads):
        older = await downloads.add(
            JobTarget(
                ServerAsset.POSTER, "https://images.test/red.jpg", media_item_id=1
            )
        )
        await hosts.asked.wait()
        newer = await downloads.add(newest)
        assert await _ending(newer) == WRITTEN
        hosts.answer.set()
        assert await _ending(older) == CANCELLED

    assert (folder / "poster.jpg").read_bytes() == jpeg("blue")
    slot = read_asset(await _title(database), ServerAsset.POSTER)
    assert slot.url == newest.source


@pytest.mark.usefixtures("title")
async def test_a_download_cancelled_while_it_is_fetched_stores_nothing(
    downloads_of: Callable[..., Downloads],
    folder: Path,
    publisher: RecordingPublisher,
    database: Database,
) -> None:
    hosts = Hosts()
    downloads = downloads_of(
        publisher, provider=RefreshingProvider(), images=hosts.clients()
    )

    async with _working(downloads):
        download = await downloads.add(
            JobTarget(
                ServerAsset.POSTER, "https://images.test/red.jpg", media_item_id=1
            )
        )
        await hosts.asked.wait()
        async with database.write_session() as session:
            downloads.queue.cancel(session, lambda target: target.media_item_id == 1)
        # It may finish unwinding later, yet is out of the way at once.
        assert downloads.queue.active == []
        assert await _ending(download) == CANCELLED

    assert not (folder / "poster.jpg").exists()
    assert "download.completed" not in publisher.names()


@pytest.mark.usefixtures("title")
async def test_a_download_is_written_into_the_folder_its_title_has_when_saved(
    downloads_of: Callable[..., Downloads],
    tmp_path: Path,
    folder: Path,
    publisher: RecordingPublisher,
    database: Database,
) -> None:
    """A sync may move a title's folder while its theme downloads."""
    after = tmp_path / "Movie (2002)"
    after.mkdir()

    async def move() -> None:
        async with database.write_session() as session:
            (await session.get_one(MediaItem, 1)).folder_path = str(after)

    downloads = downloads_of(
        publisher, provider=RefreshingProvider(), youtube_resolver=Themes(move)
    )

    await downloads.run(THEME)

    assert (after / "theme.mp3").is_file()
    assert not (folder / "theme.mp3").exists()


@pytest.mark.usefixtures("title")
@pytest.mark.parametrize("stopped", ["run", "application"])
@pytest.mark.parametrize("fails", [False, True])
async def test_a_file_being_written_is_finished_and_recorded_before_a_stop(
    downloads_of: Callable[..., Downloads],
    monkeypatch: pytest.MonkeyPatch,
    folder: Path,
    publisher: RecordingPublisher,
    database: Database,
    stopped: str,
    *,
    fails: bool,
) -> None:
    writing, release = asyncio.Event(), threading.Event()
    loop = asyncio.get_running_loop()
    write_file = media_files.write_file

    def slow_write(*args: Any, **options: Any) -> StoredFile:
        loop.call_soon_threadsafe(writing.set)
        assert release.wait(HANG_GUARD)
        if fails:
            raise OSError("disk unavailable")
        return write_file(*args, **options)

    monkeypatch.setattr(media_files, "write_file", slow_write)
    downloads = downloads_of(
        publisher, provider=RefreshingProvider(), youtube_resolver=Themes()
    )

    async with _working(downloads):
        saving = await downloads.add(THEME)
        await writing.wait()
        waiting = await downloads.add(
            JobTarget(ServerAsset.THEME, "abcDEF123_4", media_item_id=2)
        )
        stop = asyncio.create_task(
            downloads.queue.stop([saving, waiting])
            if stopped == "run"
            else downloads.runner.stop()
        )
        await asyncio.sleep(0)
        assert not stop.done()
        release.set()
        await stop

    assert await _ending(waiting) == CANCELLED
    assert await _ending(saving) == (_failed("disk unavailable") if fails else WRITTEN)
    assert (folder / "theme.mp3").exists() is not fails
    assert (theme_file_hash(await _title(database)) is not None) is not fails
    assert "download.cancelled" not in [
        event
        for event, payload in publisher.events
        if event.startswith("download.") and payload["id"] == saving.id
    ]


@pytest.mark.usefixtures("saga")
@pytest.mark.parametrize("fails", [False, True])
async def test_a_theme_being_uploaded_is_finished_before_the_application_stops(
    downloads_of: Callable[..., Downloads],
    monkeypatch: pytest.MonkeyPatch,
    publisher: RecordingPublisher,
    app_config: Settings,
    *,
    fails: bool,
) -> None:
    uploading, release = asyncio.Event(), asyncio.Event()
    provider = PlexProvider(
        server=server_of(app_config), server_id=TEST_SERVER_ID, app_config=app_config
    )

    async def upload(_server_id: str, _data: bytes) -> str:
        uploading.set()
        await release.wait()
        if fails:
            raise MediaServerError("Upload outcome unknown")
        return "remote-theme"

    monkeypatch.setattr(provider.collections.themes, "upload", upload)
    downloads = downloads_of(publisher, provider=provider, youtube_resolver=Themes())

    async with _working(downloads):
        download = await downloads.add(SAGA_THEME, "Saga")
        await uploading.wait()
        stop = asyncio.create_task(downloads.runner.stop())
        await asyncio.sleep(0)
        assert not stop.done()
        release.set()
        await stop

    assert await _ending(download) == (
        _failed("Upload outcome unknown")
        if fails
        else Ending(JobOutcome.DOWNLOADED, "uploaded to the media server")
    )


@pytest.mark.usefixtures("title")
async def test_what_a_stopping_application_interrupts_is_said_to_be_that(
    downloads_of: Callable[..., Downloads],
    publisher: RecordingPublisher,
) -> None:
    hosts = Hosts()
    downloads = downloads_of(
        publisher, provider=RefreshingProvider(), images=hosts.clients()
    )

    async with _working(downloads):
        download = await downloads.add(
            JobTarget(
                ServerAsset.POSTER, "https://images.test/red.jpg", media_item_id=1
            )
        )
        await hosts.asked.wait()

    assert await _ending(download) == CANCELLED
    [cancelled] = publisher.payloads("download.cancelled")
    assert cancelled["error"] == INTERRUPTED_MESSAGE


@pytest.mark.usefixtures("title")
async def test_a_download_cancelled_as_a_worker_takes_it_still_ends(
    downloads_of: Callable[..., Downloads],
    monkeypatch: pytest.MonkeyPatch,
    publisher: RecordingPublisher,
) -> None:
    async def cancelled(_download: Download) -> None:
        raise asyncio.CancelledError

    downloads = downloads_of(
        publisher, provider=RefreshingProvider(), youtube_resolver=Themes()
    )
    monkeypatch.setattr(downloads.runner, "run", cancelled)

    async with _working(downloads):
        assert await _ending(await downloads.add(THEME)) == CANCELLED

    assert publisher.names() == ["download.cancelled"]


@pytest.mark.parametrize(
    "target",
    [
        THEME,
        JobTarget(
            ServerAsset.SEASON_POSTER, POSTER.source, media_item_id=2, season_id=5
        ),
        SAGA_THEME,
        JobTarget(ServerAsset.POSTER, POSTER.source, collection_id=1),
    ],
    ids=["title", "season", "collection theme", "collection art"],
)
async def test_a_download_for_something_deleted_is_dropped(
    downloads_of: Callable[..., Downloads],
    publisher: RecordingPublisher,
    database: Database,
    folder: Path,
    target: JobTarget,
) -> None:
    async with database.write_session() as session:
        session.add(
            MediaItem(
                id=2, media_type=MediaType.SHOW, title="Show", folder_path=str(folder)
            )
        )
    downloads = downloads_of(
        publisher, provider=RefreshingProvider(), images=static_images(jpeg())
    )

    download = await downloads.run(target)

    assert download.ended.result() == CANCELLED
    assert publisher.names()[-1] == "download.cancelled"


@pytest.mark.parametrize("asset", [ServerAsset.THEME, ServerAsset.SEASON_POSTER])
async def test_a_title_or_season_deleted_as_its_file_is_written_drops_the_download(
    downloads_of: Callable[..., Downloads],
    monkeypatch: pytest.MonkeyPatch,
    folder: Path,
    publisher: RecordingPublisher,
    database: Database,
    asset: ServerAsset,
) -> None:
    async with database.write_session() as session:
        session.add(
            MediaItem(
                id=1, media_type=MediaType.SHOW, title="Show", folder_path=str(folder)
            )
        )
        await session.flush()
        session.add(Season(id=5, media_item_id=1, season_num=1))

    async def written(*_args: object, **_options: object) -> StoredFile:
        async with database.write_session() as session:
            await session.delete(
                await session.get_one(MediaItem, 1)
                if asset is ServerAsset.THEME
                else await session.get_one(Season, 5)
            )
        return StoredFile("hash", 1, 5)

    monkeypatch.setattr(media_files, "write_file_async", written)
    downloads = downloads_of(
        publisher,
        provider=RefreshingProvider(),
        youtube_resolver=Themes(),
        images=static_images(jpeg()),
    )

    download = await downloads.run(
        THEME
        if asset is ServerAsset.THEME
        else JobTarget(asset, POSTER.source, media_item_id=1, season_id=5)
    )

    assert download.ended.result() == CANCELLED


@pytest.mark.usefixtures("title")
async def test_a_server_that_will_not_refresh_keeps_the_download_done(
    downloads_of: Callable[..., Downloads],
    monkeypatch: pytest.MonkeyPatch,
    folder: Path,
    publisher: RecordingPublisher,
    caplog: pytest.LogCaptureFixture,
) -> None:
    provider = RefreshingProvider()
    monkeypatch.setattr(
        provider,
        "refresh_item",
        AsyncMock(side_effect=MediaServerError("Plex is not answering")),
    )
    downloads = downloads_of(publisher, provider=provider, youtube_resolver=Themes())

    download = await downloads.run(THEME)

    assert download.ended.result() == WRITTEN
    assert (folder / "theme.mp3").is_file()
    assert "Could not refresh Movie" in caplog.text


@pytest.mark.usefixtures("title")
async def test_the_work_someone_waits_on_is_marked_so(
    downloads_of: Callable[..., Downloads],
    publisher: RecordingPublisher,
) -> None:
    marked: list[bool] = []

    async def note() -> None:
        marked.append(someone_waits())

    downloads = downloads_of(
        publisher, provider=RefreshingProvider(), youtube_resolver=Themes(note)
    )

    await downloads.run(THEME)
    with waited_on():
        chosen = await downloads.add(THEME)
    await downloads.runner.run(chosen)

    assert marked == [False, True]


@pytest.mark.usefixtures("saga")
@pytest.mark.parametrize("busy", [COLLECTIONS_LOCK, collection_lock(1)])
async def test_collection_art_forgotten_while_it_is_fetched_is_not_sent(
    downloads_of: Callable[..., Downloads],
    publisher: RecordingPublisher,
    app_config: Settings,
    database: Database,
    busy: str,
) -> None:
    """The server copies are sent an image only once the collection is free."""
    storage = AssetStorage(app_config=app_config)
    fetched = asyncio.Event()

    class Placer(CollectionArtService):
        def __init__(self) -> None:
            pass

        @override
        async def fetch(self, *_args: object, **_options: object) -> Chosen:
            fetched.set()
            return Chosen(theme_audio())

    downloads = downloads_of(
        publisher,
        provider=RefreshingProvider(),
        asset_storage=storage,
        collection_art=Placer(),
    )
    target = JobTarget(ServerAsset.POSTER, POSTER.source, collection_id=1)

    async with _working(downloads):
        async with storage.asset_locks.acquire(busy):
            download = await downloads.add(target, "Saga")
            await fetched.wait()
            async with database.write_session() as session:
                downloads.queue.cancel(session, lambda other: other == target)
        assert await _ending(download) == CANCELLED

    async with database.read_session() as session:
        saga = await session.get_one(MediaCollection, 1)
    assert read_asset(saga, ServerAsset.POSTER).content_hash is None


async def test_a_title_gone_before_its_choices_are_fetched_queues_nothing(
    database: Database,
) -> None:
    downloads = idle_downloads()

    queued = await queue_saved_selection_downloads(
        5, youtube_id=None, downloads=downloads, database=database
    )

    assert (queued, downloads.active) == (0, [])
