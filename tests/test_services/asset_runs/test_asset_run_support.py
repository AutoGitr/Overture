"""Shared Assets-run download queue delegation."""

lazy import asyncio
lazy from functools import partial
lazy from pathlib import Path

lazy import pytest

lazy from overture.config import Settings
lazy from overture.db.ledger import Destination, select_art
lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.models.season import Season
lazy from overture.db.session import Database
lazy from overture.domain import (
    CURRENT_SELECTION,
    ArtRunSource,
    ArtType,
    DeliveryChannel,
    DownloadStatus,
    LifecycleStatus,
    MediaType,
    ServerAsset,
    ServerType,
)
lazy from overture.media_servers.jellyfin.provider import JellyfinProvider
lazy from overture.schemas.asset_runs import ArtRunRequest, ThemeRunRequest
lazy from overture.services.asset_runs import run as asset_run
lazy from overture.services.asset_runs.run import AssetRuns
lazy from overture.services.asset_runs.support import queue_download, report_downloads
lazy from overture.services.downloads.queue import (
    Download,
    DownloadQueue,
    JobTarget,
    QueuedJob,
)
lazy from overture.services.downloads.targets import Target
lazy from overture.utils.art_urls import PublicArtUrl
lazy from overture.utils.errors import NotFoundError
lazy from overture.utils.locks import KeyedLock
lazy from tests.helpers.asset_run_helpers import (
    ArtRunWork,
    Context,
    make_asset_runs,
    progress_logs,
    public_index,
    use_art_work,
)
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
    idle_downloads,
    queued_targets,
)
lazy from tests.helpers.waits import HANG_GUARD


def _movie(number: int) -> MediaItem:
    return MediaItem(id=number, media_type=MediaType.MOVIE, title="Movie")


async def _queue(
    target: Target, downloads: DownloadQueue, database: Database
) -> QueuedJob | None:
    return await queue_download(
        target,
        target.download("abcDEF123_4"),
        downloads=downloads,
        asset_locks=KeyedLock[int | str](),
        database=database,
    )


POSTER = JobTarget(ServerAsset.POSTER, "https://x/poster.jpg", media_item_id=1)
THEME = JobTarget(ServerAsset.THEME, "abcDEF123_4", media_item_id=1)


async def test_a_run_queues_what_a_slot_that_is_still_empty_was_planned_to_hold(
    database: Database,
) -> None:
    downloads = idle_downloads()
    show = MediaItem(id=1, media_type=MediaType.SHOW, title="Show")
    season = Season(id=3, media_item_id=1, season_num=1)
    async with database.write_session() as session:
        session.add(show)
        await session.flush()
        session.add(season)
    poster = Target(show, ServerAsset.POSTER)

    queued = [
        await _queue(target, downloads, database)
        for target in (poster, poster, Target(season, ServerAsset.SEASON_POSTER, show))
    ]

    assert [job.created for job in queued if job] == [True, False, True]
    assert [(job.asset, job.season_id) for job in queued_targets(downloads)] == [
        (ServerAsset.POSTER, None),
        (ServerAsset.SEASON_POSTER, 3),
    ]


@pytest.mark.parametrize(
    "target",
    [
        Target(_movie(1), ServerAsset.POSTER),
        Target(_movie(1), ServerAsset.THEME),
        Target(_movie(2), ServerAsset.POSTER),
        Target(stored_collection(id=5), ServerAsset.THEME),
    ],
    ids=["newer poster", "newer theme", "title gone", "collection gone"],
)
async def test_a_slot_whose_selection_changed_since_planning_is_left_alone(
    target: Target, database: Database
) -> None:
    downloads = idle_downloads()
    async with database.write_session() as session:
        item = seed_theme(_movie(1), "newer")
        select_art(item, ServerAsset.POSTER, PublicArtUrl("https://x/newer.jpg"))
        session.add(item)

    assert await _queue(target, downloads, database) is None
    assert downloads.active == []


async def _downloads(
    downloads: DownloadQueue, database: Database, *targets: JobTarget
) -> list[Download]:
    async with database.write_session() as session:
        return [
            downloads.queue_job(session, target, "Alien").download for target in targets
        ]


async def test_a_run_reports_how_each_download_it_queued_ends_as_it_does(
    database: Database,
) -> None:
    context = Context(database)
    job = context.job
    downloads = idle_downloads()
    poster, theme = await _downloads(downloads, database, POSTER, THEME)

    async def reported() -> bool:
        return bool(progress_logs(context))

    async with asyncio.timeout(HANG_GUARD), report_downloads(job, downloads) as follow:
        follow(poster, "Alien (poster)")
        follow(theme, "Alien (theme)")
        downloads.end(poster, DownloadStatus.COMPLETED)
        # Matching goes on meanwhile.
        await context.publisher.wait_until(reported)
        assert progress_logs(context) == ["Downloaded Alien (poster) - written to disk"]
        downloads.end(theme, DownloadStatus.FAILED, error="disk full")

    assert progress_logs(context)[1:] == [
        "Error Alien (theme) - download failed: disk full"
    ]
    assert job.settled == 2
    # A download's outcome follows the target's decision; it is not a new target.
    assert job.done == 0


async def test_a_download_someone_else_cancels_is_reported(database: Database) -> None:
    context = Context(database)
    downloads = idle_downloads()
    [poster] = await _downloads(downloads, database, POSTER)

    async with report_downloads(context.job, downloads) as follow:
        follow(poster, "Alien (poster)")
        async with database.write_session() as session:
            downloads.cancel(session, lambda target: target == POSTER)

    assert progress_logs(context) == ["Skipped Alien (poster) - download cancelled"]


@pytest.mark.parametrize("matching", [True, False])
async def test_a_stopped_run_cancels_the_downloads_it_queued_and_no_others(
    monkeypatch: pytest.MonkeyPatch,
    *,
    app_config: Settings,
    database: Database,
    matching: bool,
) -> None:
    context = Context(database)
    downloads = idle_downloads()
    background = JobTarget(ServerAsset.BACKGROUND, "https://x/b.jpg", media_item_id=1)
    [others] = await _downloads(downloads, database, background)
    use_art_work(
        monkeypatch,
        ArtRunWork(
            [(_movie(1), ArtType.POSTER, None)],
            public_index(1, poster_url="https://db.example/poster.jpg"),
        ),
    )
    reached = asyncio.Event()

    async def queue(
        _target: Target, download: JobTarget, **_kwargs: object
    ) -> QueuedJob:
        async with database.write_session() as session:
            queued = downloads.queue_job(session, download, "Movie")
        if matching:
            reached.set()
        await asyncio.sleep(0)
        return queued

    async def record_checks(*_args: object, **_kwargs: object) -> None:
        # The last a run does before it waits for its downloads.
        reached.set()

    monkeypatch.setattr(asset_run, "queue_download", queue)
    monkeypatch.setattr(asset_run, "record_checks", record_checks)
    runs = make_asset_runs(
        downloads=downloads, app_config=app_config, database=database
    )
    params = ArtRunRequest(source_order=[CURRENT_SELECTION, ArtRunSource.OVERTUREDB])

    assert context.slot.start(partial(runs.run, params=params))
    async with asyncio.timeout(HANG_GUARD):
        await reached.wait()
        assert context.slot.stop()
        await context.slot.wait_idle()

    assert context.terminal().status is LifecycleStatus.STOPPED
    assert downloads.active == [others]
    # The run says it was stopped; it does not list what that cancelled.
    assert len(progress_logs(context)) == int(not matching)


async def test_a_run_that_fails_still_reports_the_downloads_it_queued(
    database: Database,
) -> None:
    context = Context(database)
    downloads = idle_downloads()
    [poster] = await _downloads(downloads, database, POSTER)

    async def fail() -> None:
        async with report_downloads(context.job, downloads) as follow:
            follow(poster, "Alien (poster)")
            asyncio.get_running_loop().call_soon(
                downloads.end, poster, DownloadStatus.COMPLETED
            )
            raise OSError("disk full")

    with pytest.raises(OSError, match="disk full"):
        await fail()

    assert progress_logs(context) == ["Downloaded Alien (poster) - written to disk"]


async def test_a_run_refreshes_the_files_of_its_titles_a_batch_at_a_time(
    runs: AssetRuns,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    database: Database,
) -> None:
    monkeypatch.setattr(asset_run, "CHUNK_SIZE", 1)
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

    await runs.refresh(ThemeRunRequest(item_ids=[1, 2]), NullEventPublisher())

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
    box = Destination(TEST_SERVER_ID, "box", DeliveryChannel.FILE)
    async with database.write_session() as session:
        for number, title in enumerate(("Bare", "Saga"), start=1):
            row = stored_collection(
                id=number,
                title=title,
                server_item_id="box" if title == "Saga" else "bare",
                server_path=f"/config/{title} [boxset]",
            )
            if title == "Saga":
                seed_theme(
                    row, "abcDEF123_4", file_hash="deleted since", destination=box
                )
            session.add(row)
            await session.flush()
            session.add(managing_rule(number))

    publisher = RecordingPublisher()
    runs = make_asset_runs(
        provider_registry=NoopProviderRegistry(provider),
        app_config=app_config,
        database=database,
    )
    await runs.refresh(ThemeRunRequest(all_collections=True), publisher)

    assert publisher.events == [
        ("collection.updated", {"collection_id": 2, "titles": False})
    ]
    with pytest.raises(NotFoundError, match="no longer exists"):
        await runs.refresh_theme_folder(stored_collection(id=9), publisher)
