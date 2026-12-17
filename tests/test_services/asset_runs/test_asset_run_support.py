"""Shared Assets-run download queue delegation."""

lazy from pathlib import Path
lazy from typing import Any

lazy import pytest

lazy from overture.config import Settings
lazy from overture.db.ledger import Destination, select_art
lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.models.season import Season
lazy from overture.db.session import Database
lazy from overture.domain import (
    ArtType,
    DeliveryChannel,
    MediaType,
    ServerAsset,
    ServerType,
)
lazy from overture.integrations.proxy import ProxyClientManager
lazy from overture.media_servers.jellyfin import JellyfinProvider
lazy from overture.schemas.asset_runs import ThemeRunRequest
lazy from overture.services.asset_runs import support
lazy from overture.services.asset_runs.support import (
    CheckedStamper,
    SelectionChangedError,
    queue_download,
    refresh_folder_themes,
    refresh_scope,
)
lazy from overture.services.downloads.queue import DownloadQueue, JobTarget, QueuedJob
lazy from overture.services.downloads.youtube import YouTubeResolver
lazy from overture.services.image_workers import ImageWorkers
lazy from overture.services.storage.assets import AssetStorage
lazy from overture.utils.art_urls import PublicArtUrl
lazy from overture.utils.errors import NotFoundError
lazy from overture.utils.locks import KeyedLock
lazy from overture.utils.time import utc_now
lazy from overture.ws.events import EventPublisher
lazy from tests.helpers.collection_helpers import managing_rule, stored_collection
lazy from tests.helpers.factories import seed_theme, theme_file_hash
lazy from tests.helpers.media_servers import (
    TEST_SERVER_ID,
    configure,
    served_item,
    server_of,
)
lazy from tests.helpers.publishers import NullEventPublisher
lazy from tests.helpers.runtime_helpers import (
    NoopProviderRegistry,
    RecordingPublisher,
    make_downloads,
    make_local_assets,
    unused,
)


def _download_service(
    monkeypatch: pytest.MonkeyPatch,
    *,
    created: bool = True,
    app_config: Settings,
    database: Database,
) -> tuple[DownloadQueue, list[JobTarget]]:
    """Build a real download queue with queue_job stubbed out."""
    downloads = make_downloads(
        unused(EventPublisher),
        provider_registry=NoopProviderRegistry(),
        asset_storage=AssetStorage(app_config=app_config),
        image_workers=ImageWorkers(app_config.IMAGE_WORKERS),
        image_clients=unused(ProxyClientManager),
        youtube_resolver=unused(YouTubeResolver),
        app_config=app_config,
        database=database,
    ).queue
    calls: list[JobTarget] = []

    async def fake_queue_job(
        _session: Any, target: JobTarget, **_kwargs: Any
    ) -> QueuedJob:
        calls.append(target)
        return QueuedJob("job-id", created=created)

    monkeypatch.setattr(downloads, "queue_job", fake_queue_job)
    return downloads, calls


async def test_queue_download_returns_created_flag(
    monkeypatch: pytest.MonkeyPatch,
    *,
    app_config: Settings,
    database: Database,
) -> None:
    async with database.write_session() as session:
        session.add(
            MediaItem(
                id=1,
                media_type=MediaType.MOVIE,
                title="Movie",
                folder_path="/media/movies/Movie",
            )
        )
    downloads, calls = _download_service(
        monkeypatch, created=True, app_config=app_config, database=database
    )

    created = await queue_download(
        JobTarget.art(1, ArtType.POSTER, "https://x/poster.jpg"),
        planned=None,
        downloads=downloads,
        asset_locks=KeyedLock[int | str](),
        on_queued=lambda _job_id: None,
        database=database,
    )

    assert created is True
    assert calls == [JobTarget.art(1, ArtType.POSTER, "https://x/poster.jpg")]


async def test_queue_download_returns_false_when_not_created(
    monkeypatch: pytest.MonkeyPatch,
    *,
    app_config: Settings,
    database: Database,
) -> None:
    async with database.write_session() as session:
        session.add(
            MediaItem(
                id=1,
                media_type=MediaType.SHOW,
                title="Show",
                folder_path="/media/shows/Show",
            )
        )
        session.add(
            Season(
                id=3,
                media_item_id=1,
                season_num=1,
                title="Season 1",
            )
        )
    downloads, calls = _download_service(
        monkeypatch, created=False, app_config=app_config, database=database
    )

    created = await queue_download(
        JobTarget.art(1, ArtType.SEASON_POSTER, "https://x/season.jpg", season_id=3),
        planned=None,
        downloads=downloads,
        asset_locks=KeyedLock[int | str](),
        on_queued=lambda _job_id: None,
        database=database,
    )

    assert created is False
    assert calls[0].season_id == 3


async def test_queue_download_refuses_a_slot_whose_selection_changed(
    monkeypatch: pytest.MonkeyPatch,
    *,
    app_config: Settings,
    database: Database,
) -> None:
    async with database.write_session() as session:
        item = seed_theme(
            MediaItem(
                id=1,
                media_type=MediaType.MOVIE,
                title="Movie",
                folder_path="/media/movies/Movie",
            ),
            "newer",
        )
        select_art(item, ServerAsset.POSTER, PublicArtUrl("https://x/newer.jpg"))
        session.add(item)
    downloads, calls = _download_service(
        monkeypatch, app_config=app_config, database=database
    )

    for target in (
        JobTarget.art(1, ArtType.POSTER, "https://x/planned.jpg"),
        JobTarget.theme(1, "planned"),
        JobTarget.art(2, ArtType.POSTER, "https://x/gone.jpg"),
    ):
        with pytest.raises(SelectionChangedError):
            await queue_download(
                target,
                planned=None,
                downloads=downloads,
                asset_locks=KeyedLock[int | str](),
                on_queued=lambda _job_id: None,
                database=database,
            )

    assert calls == []


async def test_a_slot_of_a_collection_gone_from_the_servers_is_not_filled(
    monkeypatch: pytest.MonkeyPatch, *, app_config: Settings, database: Database
) -> None:
    downloads, calls = _download_service(
        monkeypatch, app_config=app_config, database=database
    )

    with pytest.raises(SelectionChangedError):
        await queue_download(
            JobTarget.collection_theme(5, "Saga", "abcDEF123_4"),
            planned=None,
            downloads=downloads,
            asset_locks=KeyedLock[int | str](),
            on_queued=lambda _job_id: None,
            database=database,
        )

    assert calls == []


async def test_stamps_are_written_once_a_batch_is_full(
    monkeypatch: pytest.MonkeyPatch, database: Database
) -> None:
    monkeypatch.setattr(support, "CHUNK_SIZE", 2)
    async with database.write_session() as session:
        session.add_all(
            MediaItem(id=n, media_type=MediaType.MOVIE, title=str(n)) for n in (1, 2)
        )
    stamper = CheckedStamper(database=database)

    await stamper.add(item_id=1)
    await stamper.add(item_id=2)

    async with database.read_session() as session:
        for number in (1, 2):
            assert (await session.get_one(MediaItem, number)).last_matched_at


async def test_a_run_refreshes_the_files_of_its_titles_a_batch_at_a_time(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    app_config: Settings,
    database: Database,
) -> None:
    monkeypatch.setattr(support, "CHUNK_SIZE", 1)
    async with database.write_session() as session:
        session.add_all(
            seed_theme(
                served_item(
                    id=n,
                    media_type=MediaType.MOVIE,
                    title=str(n),
                    folder_path=str(tmp_path / str(n)),
                ),
                "abcDEF123_4",
                file_hash="held",
            )
            for n in (1, 2)
        )
    local_assets = make_local_assets(app_config=app_config, database=database)

    await refresh_scope(
        ThemeRunRequest(item_ids=[1, 2]),
        local_assets=local_assets,
        asset_locks=KeyedLock[int | str](),
        provider_registry=NoopProviderRegistry(collections=False),
        publisher=NullEventPublisher(),
        database=database,
    )

    async with database.read_session() as session:
        for number in (1, 2):
            assert theme_file_hash(await session.get_one(MediaItem, number)) is None


async def test_only_collections_holding_a_theme_have_their_folders_read(
    tmp_path: Path, *, app_config: Settings, database: Database
) -> None:
    configure(app_config, type=ServerType.JELLYFIN, collections_path=tmp_path)
    folder = tmp_path / "Saga [boxset]"
    folder.mkdir()
    provider = JellyfinProvider(
        server=server_of(app_config, ServerType.JELLYFIN),
        server_id=TEST_SERVER_ID,
        app_config=app_config,
    )
    registry = NoopProviderRegistry(provider)
    box = Destination(TEST_SERVER_ID, "box", DeliveryChannel.FILE)
    async with database.write_session() as session:
        for number, title in enumerate(("Bare", "Saga"), start=1):
            row = stored_collection(
                id=number,
                title=title,
                server_item_id="box" if title == "Saga" else "bare",
                server_path=f"/config/{title} [boxset]",
                last_synced_at=utc_now(),
            )
            if title == "Saga":
                seed_theme(
                    row, "abcDEF123_4", file_hash="deleted since", destination=box
                )
            session.add(row)
            await session.flush()
            session.add(managing_rule(number))

    publisher = RecordingPublisher()
    await refresh_scope(
        ThemeRunRequest(all_collections=True),
        local_assets=make_local_assets(app_config=app_config, database=database),
        asset_locks=KeyedLock[int | str](),
        provider_registry=registry,
        publisher=publisher,
        database=database,
    )

    assert publisher.events == [
        ("collection.updated", {"collection_id": 2, "titles": False})
    ]
    with pytest.raises(NotFoundError, match="no longer exists"):
        await refresh_folder_themes(
            stored_collection(id=9),
            asset_locks=KeyedLock[int | str](),
            provider_registry=registry,
            publisher=publisher,
            database=database,
        )
