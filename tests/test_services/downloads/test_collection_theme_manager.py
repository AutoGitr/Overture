"""Collection theme download queue and processing tests."""

lazy from collections.abc import Collection
lazy from functools import partial
lazy from pathlib import Path
lazy from typing import Any, cast, override

lazy import pytest
lazy from sqlmodel.ext.asyncio.session import AsyncSession

lazy from overture.config import Settings
lazy from overture.db.ledger import (
    ContentFacts,
    missing_deliveries,
    record_content,
    select_theme,
)
lazy from overture.db.models.download_job import DownloadJob
lazy from overture.db.session import Database
lazy from overture.domain import (
    AssetStatus,
    JobStatus,
    MediaType,
    ServerAsset,
    ServerType,
    ThemeIdSource,
)
lazy from overture.media_servers.errors import MediaServerError
lazy from overture.media_servers.jellyfin import JellyfinProvider
lazy from overture.media_servers.plex import PlexProvider
lazy from overture.media_servers.plex.provider import (
    PlexCollections,
    PlexCollectionThemes,
)
lazy from overture.repositories.collections import CollectionRepository
lazy from overture.services.art.collection_art import CollectionArtService
lazy from overture.services.asset_runs.support import refresh_folder_themes
lazy from overture.services.downloads.art import DownloadArtHandler
lazy from overture.services.downloads.collection_theme import (
    reupload_collection_theme,
)
lazy from overture.services.downloads.events import DownloadEventPublisher
lazy from overture.services.downloads.queue import DownloadQueue, JobTarget
lazy from overture.services.downloads.runner import DownloadRunner
lazy from overture.services.downloads.theme import DownloadThemeHandler
lazy from overture.services.downloads.youtube import (
    DownloadError,
    ThemeAudio,
    YouTubeResolver,
)
lazy from overture.services.storage.assets import AssetStorage
lazy from overture.utils.hashing import compute_bytes_hash
lazy from overture.utils.locks import KeyedLock
lazy from overture.utils.time import utc_now
lazy from tests.helpers.collection_helpers import stored_collection
lazy from tests.helpers.factories import server_ref, theme_of
lazy from tests.helpers.media_servers import TEST_SERVER_ID, configure, server_of
lazy from tests.helpers.runtime_helpers import (
    Downloads,
    NoopProviderRegistry,
    RecordingPublisher,
    unused,
)


def _download_service(
    publisher: RecordingPublisher | None = None,
    *,
    youtube_resolver: YouTubeResolver | None = None,
    provider: object | None = None,
    database: Database,
    app_config: Settings,
) -> Downloads:
    pub = publisher or RecordingPublisher()
    events = DownloadEventPublisher(pub)
    queue = DownloadQueue(events=events, database=database)
    runner = DownloadRunner(
        queue=queue,
        collection_art=unused(CollectionArtService),
        art_handler=unused(DownloadArtHandler),
        theme_handler=DownloadThemeHandler(
            asset_storage=unused(AssetStorage),
            youtube_resolver=youtube_resolver or unused(YouTubeResolver),
            database=database,
        ),
        provider_registry=NoopProviderRegistry(provider),
        events=events,
        publisher=pub,
        asset_locks=AssetStorage(app_config=app_config).asset_locks,
        app_config=app_config,
        database=database,
    )
    return Downloads(queue, runner)


async def test_enqueue_supersedes_a_previous_upload_to_the_same_collection(
    *, app_config: Settings, database: Database
) -> None:
    await _listed_collection(database)
    queue = _download_service(app_config=app_config, database=database).queue

    async with database.write_session() as session:
        job1_id, created1 = await queue.queue_job(
            session,
            JobTarget.collection_theme(1, "Collection", "abcDEF123_4"),
        )

        assert created1 is True
        assert await queue.snapshot_events() == []

        job2_id, created2 = await queue.queue_job(
            session,
            JobTarget.collection_theme(1, "Collection", "different_youtube_id"),
        )

        assert created2 is True
        assert job2_id != job1_id

    async with database.read_session() as session:
        job1 = await session.get(DownloadJob, job1_id)
        assert job1 is not None
        assert job1.status is JobStatus.CANCELLED


async def test_process_job_broadcasts_failed_payload_on_download_error(
    *, app_config: Settings, database: Database
) -> None:
    class FailingYoutubeResolver:
        async def download_audio(self, *_args: object, **_kwargs: object) -> ThemeAudio:
            raise DownloadError("api_key=secret")

    await _listed_collection(database)
    publisher = RecordingPublisher()
    queue, runner = _download_service(
        publisher,
        youtube_resolver=cast("Any", FailingYoutubeResolver()),
        database=database,
        app_config=app_config,
    )
    async with database.write_session() as session:
        job_id, _ = await queue.queue_job(
            session,
            JobTarget.collection_theme(1, "Collection", "abcDEF123_4"),
        )
    await runner.process_job(job_id)

    assert [event for event, _ in publisher.events] == [
        "download.started",
        "download.failed",
    ]


class Resolver:
    def __init__(self) -> None:
        self.downloaded: list[str] = []

    async def download_audio(
        self,
        youtube_id: str,
        min_duration: int = 30,
        max_duration: int = 300,
        progress_callback: object = None,
        *,
        normalize_loudness: bool = False,
    ) -> ThemeAudio:
        del min_duration, max_duration, progress_callback, normalize_loudness
        self.downloaded.append(youtube_id)
        return ThemeAudio(
            audio_bytes=b"mp3",
            title="YouTube Theme",
            duration=123,
            fingerprint="collection-fp",
        )


async def _listed_collection(
    database: Database, server_path: str | None = None
) -> None:
    async with database.write_session() as session:
        session.add(
            stored_collection(
                server_item_id="collection-1",
                media_type=MediaType.MOVIE,
                title="Collection",
                server_path=server_path,
                last_synced_at=utc_now(),
            )
        )


@pytest.mark.parametrize("upload_fails", [False, True])
async def test_process_job_persists_complete_collection_theme_provenance(
    db_session: AsyncSession,
    *,
    app_config: Settings,
    database: Database,
    upload_fails: bool,
) -> None:
    class Themes(PlexCollectionThemes):
        @override
        async def upload(self, server_item_id: str, mp3_bytes: bytes) -> str:
            if upload_fails:
                raise MediaServerError("Plex rejected the collection theme upload")
            return "/themes/uploaded"

    class Provider(PlexProvider):
        def __init__(self, **options: Any) -> None:
            super().__init__(**options)
            self.collections = PlexCollections(self)
            self.collections.themes = Themes(self.client)

    await _listed_collection(database)
    publisher = RecordingPublisher()
    queue, runner = _download_service(
        publisher,
        youtube_resolver=cast("Any", Resolver()),
        provider=Provider(
            server=server_of(app_config, Provider.server_type),
            server_id=TEST_SERVER_ID,
            app_config=app_config,
        ),
        database=database,
        app_config=app_config,
    )
    async with database.write_session() as session:
        job_id, _ = await queue.queue_job(
            session,
            JobTarget.collection_theme(1, "Collection", "VENZKx1iFzA"),
        )
    await runner.process_job(job_id)

    row = await CollectionRepository(db_session).get(1)
    assert row is not None
    if upload_fails:
        assert theme_of(row).youtube_id is None
        job = await db_session.get(DownloadJob, job_id)
        assert job is not None
        assert job.error_message == "Plex rejected the collection theme upload"
        assert publisher.events[-1][0] == "download.failed"
        return
    assert theme_of(row).youtube_id == "VENZKx1iFzA"
    assert theme_of(row).youtube_title == "YouTube Theme"
    assert theme_of(row).youtube_duration == 123
    assert server_ref(row, ServerAsset.THEME) == "/themes/uploaded"
    assert theme_of(row).status is AssetStatus.COMPLETE
    assert publisher.events[-2] == (
        "collection.updated",
        {"collection_id": 1, "titles": False},
    )


@pytest.mark.parametrize("refresh_fails", [False, True])
async def test_jellyfin_collection_theme_is_written_to_the_boxset_folder(
    tmp_path: Path,
    db_session: AsyncSession,
    refresh_fails: bool,
    *,
    app_config: Settings,
    database: Database,
) -> None:
    """The theme is recorded once written, whether or not Jellyfin then refreshes."""
    refreshed: list[str] = []

    class Provider(JellyfinProvider):
        @override
        async def refresh_item(
            self, item_id: str, *, unlock: Collection[ServerAsset]
        ) -> None:
            refreshed.append(item_id)
            if refresh_fails:
                raise MediaServerError("Jellyfin is not answering")

    folder = tmp_path / "Star Wars [boxset]"
    folder.mkdir()
    configure(app_config, type=ServerType.JELLYFIN, collections_path=tmp_path)
    # Jellyfin names its own path for the folder; only the name carries over.
    await _listed_collection(database, "/config/data/collections/Star Wars [boxset]")
    queue, runner = _download_service(
        youtube_resolver=cast("Any", Resolver()),
        provider=Provider(
            server=server_of(app_config, Provider.server_type),
            server_id=TEST_SERVER_ID,
            app_config=app_config,
        ),
        database=database,
        app_config=app_config,
    )
    async with database.write_session() as session:
        job_id, _ = await queue.queue_job(
            session,
            JobTarget.collection_theme(1, "Collection", "VENZKx1iFzA"),
        )
    await runner.process_job(job_id)

    assert (folder / "theme.mp3").read_bytes() == b"mp3"
    assert refreshed == ["collection-1"]
    row = await CollectionRepository(db_session).get(1)
    assert row is not None
    assert theme_of(row).youtube_id == "VENZKx1iFzA"
    stat = (folder / "theme.mp3").stat()
    assert server_ref(row, ServerAsset.THEME) is None
    [folder_copy] = theme_of(row).deliveries
    assert folder_copy.observed_hash == theme_of(row).content_hash is not None
    assert theme_of(row).fingerprint == "collection-fp"
    assert folder_copy.fingerprint == "collection-fp"
    assert (folder_copy.file_size, folder_copy.file_mtime_ns) == (
        stat.st_size,
        stat.st_mtime_ns,
    )


async def test_jellyfin_collection_theme_needs_the_collections_path(
    db_session: AsyncSession, *, app_config: Settings, database: Database
) -> None:
    await _listed_collection(database, "/data/Star Wars [boxset]")
    queue, runner = _download_service(
        youtube_resolver=cast("Any", Resolver()),
        provider=JellyfinProvider(
            server=server_of(app_config, ServerType.JELLYFIN),
            server_id=TEST_SERVER_ID,
            app_config=app_config,
        ),
        database=database,
        app_config=app_config,
    )
    async with database.write_session() as session:
        job_id, _ = await queue.queue_job(
            session,
            JobTarget.collection_theme(1, "Collection", "VENZKx1iFzA"),
        )
    await runner.process_job(job_id)

    job = await db_session.get(DownloadJob, job_id)
    assert job is not None
    assert job.error_message == (
        "Set MEDIA_SERVER_JELLYFIN_COLLECTIONS_PATH to store collection themes"
    )


async def test_a_jellyfin_folder_without_its_theme_file_is_found(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    app_config: Settings,
    database: Database,
) -> None:
    class Provider(JellyfinProvider):
        @override
        async def refresh_item(
            self, item_id: str, *, unlock: Collection[ServerAsset]
        ) -> None:
            del item_id, unlock

    folder = tmp_path / "Star Wars [boxset]"
    folder.mkdir()
    configure(app_config, type=ServerType.JELLYFIN, collections_path=tmp_path)
    await _listed_collection(database, "/config/data/collections/Star Wars [boxset]")
    publisher = RecordingPublisher()
    provider = Provider(
        server=server_of(app_config, Provider.server_type),
        server_id=TEST_SERVER_ID,
        app_config=app_config,
    )
    queue, runner = _download_service(
        publisher,
        youtube_resolver=cast("Any", Resolver()),
        provider=provider,
        database=database,
        app_config=app_config,
    )
    async with database.write_session() as session:
        job_id, _ = await queue.queue_job(
            session, JobTarget.collection_theme(1, "Collection", "VENZKx1iFzA")
        )
    await runner.process_job(job_id)
    refresh = partial(
        refresh_folder_themes,
        asset_locks=KeyedLock[int | str](),
        provider_registry=NoopProviderRegistry(provider),
        publisher=publisher,
        database=database,
    )

    async with database.read_session() as session:
        row = await CollectionRepository(session).get(1)
    assert row is not None
    assert not missing_deliveries(theme_of(row))

    publisher.events.clear()
    original_write_session = database.write_session

    def fail_write() -> Any:
        raise AssertionError("refresh_folder_themes must not open write_session")

    monkeypatch.setattr(database, "write_session", fail_write)
    unchanged = await refresh(row)
    assert not missing_deliveries(theme_of(unchanged))
    assert publisher.events == []

    monkeypatch.setattr(database, "write_session", original_write_session)
    (folder / "theme.mp3").unlink()
    refreshed = await refresh(row)
    assert missing_deliveries(theme_of(refreshed))
    assert publisher.events == [
        ("collection.updated", {"collection_id": 1, "titles": False})
    ]


@pytest.mark.parametrize("file_intact", [True, False])
async def test_a_theme_is_sent_again_from_the_file_held_or_else_its_video(
    tmp_path: Path,
    *,
    app_config: Settings,
    database: Database,
    file_intact: bool,
) -> None:
    class Provider(JellyfinProvider):
        @override
        async def refresh_item(
            self, item_id: str, *, unlock: Collection[ServerAsset]
        ) -> None:
            del item_id, unlock

    folder = tmp_path / "Saga [boxset]"
    folder.mkdir()
    configure(app_config, type=ServerType.JELLYFIN, collections_path=tmp_path)
    await _listed_collection(database, "/config/data/collections/Saga [boxset]")
    publisher = RecordingPublisher()
    registry = NoopProviderRegistry(
        Provider(
            server=server_of(app_config, Provider.server_type),
            server_id=TEST_SERVER_ID,
            app_config=app_config,
        )
    )
    async with database.write_session() as session:
        row = await CollectionRepository(session).get(1)
        assert row is not None
        select_theme(
            row, "VENZKx1iFzA", source=ThemeIdSource.DOWNLOAD, title=None, duration=None
        )
        record_content(
            row, ServerAsset.THEME, ContentFacts(compute_bytes_hash(b"mp3"), "fp")
        )
        session.add(row)
    resolver = Resolver()
    (folder / "theme.mp3").write_bytes(b"mp3" if file_intact else b"changed")
    await reupload_collection_theme(
        1,
        theme_handler=DownloadThemeHandler(
            asset_storage=unused(AssetStorage),
            youtube_resolver=cast("Any", resolver),
            database=database,
        ),
        provider_registry=registry,
        asset_storage=AssetStorage(app_config=app_config),
        publisher=publisher,
        database=database,
    )

    assert resolver.downloaded == ([] if file_intact else ["VENZKx1iFzA"])
    assert (folder / "theme.mp3").read_bytes() == b"mp3"
    async with database.read_session() as session:
        row = await CollectionRepository(session).get(1)
    assert row is not None
    assert not missing_deliveries(theme_of(row))
    assert publisher.names() == ["collection.updated"]
