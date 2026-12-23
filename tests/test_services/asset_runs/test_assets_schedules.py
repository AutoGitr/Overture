"""Assets schedule persistence and queued execution tests."""

lazy import asyncio
lazy from datetime import UTC, datetime
lazy from typing import override

lazy import pytest
lazy from pydantic import ValidationError
lazy from sqlalchemy.exc import SQLAlchemyError
lazy from sqlmodel.ext.asyncio.session import AsyncSession

lazy from overture.config import Settings
lazy from overture.db.models.download_job import DownloadJob
lazy from overture.db.session import Database
lazy from overture.domain import (
    CURRENT_SELECTION,
    ArtRunSource,
    ArtType,
    JobKind,
    JobStatus,
    JobType,
    MediaType,
    RecentUnit,
    ThemeRunSource,
)
lazy from overture.integrations.proxy import ProxyClientManager
lazy from overture.jobs.registry import BackgroundJobRegistry
lazy from overture.jobs.runner import JobContext
lazy from overture.jobs.slot import ManagedBackgroundJob
lazy from overture.schemas.asset_runs import (
    ArtRunRequest,
    AssetsArtConfig,
    AssetsRequest,
    AssetsScheduleWrite,
    AssetsStopRequest,
    AssetsThemeConfig,
    ThemeRunRequest,
)
lazy from overture.schemas.common import Status
lazy from overture.services import assets as module
lazy from overture.services.art.candidates import ArtCandidates
lazy from overture.services.art.collection_art import CollectionArtService
lazy from overture.services.art.matcher import ArtMatcher
lazy from overture.services.assets import AssetsService
lazy from overture.services.downloads.youtube import YouTubeResolver
lazy from overture.services.image_workers import ImageWorkers
lazy from overture.services.schedules.scheduler import SchedulerService
lazy from overture.services.storage.assets import AssetStorage
lazy from overture.utils.errors import ConflictError
lazy from overture.ws.events import EventPublisher
lazy from tests.helpers.media_servers import served_item
lazy from tests.helpers.publishers import NullEventPublisher
lazy from tests.helpers.runtime_helpers import (
    NoopProviderRegistry,
    RecordingPublisher,
    make_downloads,
    make_local_assets,
    quiet_candidates,
    unused,
)
lazy from tests.helpers.waits import HANG_GUARD


def _assets_body(
    name: str,
    *,
    art: bool = True,
    enabled: bool = True,
    cron_expression: str = "0 3 * * *",
    library_id: str = "1:1",
    themes: bool = True,
) -> AssetsScheduleWrite:
    return AssetsScheduleWrite(
        name=name,
        enabled=enabled,
        cron_expression=cron_expression,
        config=AssetsRequest(
            library_ids=[library_id],
            skip_recent_val=1,
            skip_recent_unit=RecentUnit.DAYS,
            art=(
                AssetsArtConfig(
                    art_types=[ArtType.POSTER],
                    source_order=[CURRENT_SELECTION, ArtRunSource.LOCAL_ART_MATCHING],
                )
                if art
                else None
            ),
            themes=(
                AssetsThemeConfig(
                    source_order=[CURRENT_SELECTION, ThemeRunSource.YOUTUBE_SEARCH]
                )
                if themes
                else None
            ),
        ),
    )


def _assets_schedule_service(
    background_jobs: BackgroundJobRegistry | None = None,
    *,
    app_config: Settings,
    database: Database,
    publisher: EventPublisher | None = None,
) -> AssetsService:
    publisher = publisher or NullEventPublisher()
    asset_storage = AssetStorage(app_config=app_config)
    image_workers = ImageWorkers(app_config.IMAGE_WORKERS)
    provider_registry = NoopProviderRegistry()
    downloads = make_downloads(
        publisher,
        provider_registry=provider_registry,
        asset_storage=asset_storage,
        image_workers=image_workers,
        image_clients=unused(ProxyClientManager),
        youtube_resolver=unused(YouTubeResolver),
        app_config=app_config,
        database=database,
    ).queue
    return AssetsService(
        background_jobs=background_jobs
        or BackgroundJobRegistry(publisher, database=database),
        downloads=downloads,
        asset_locks=asset_storage.asset_locks,
        provider_registry=provider_registry,
        art_matcher=ArtMatcher(
            image_workers=image_workers,
            local_assets=make_local_assets(
                app_config=app_config, database=database, asset_storage=asset_storage
            ),
            provider_registry=provider_registry,
            candidates=unused(ArtCandidates),
            image_clients=unused(ProxyClientManager),
            app_config=app_config,
            database=database,
            compare_concurrency=2,
        ),
        art=unused(CollectionArtService),
        candidates=quiet_candidates(app_config=app_config, database=database),
        youtube_resolver=unused(YouTubeResolver),
        scheduler=SchedulerService(app_config=app_config),
        publisher=publisher,
        app_config=app_config,
        local_assets=make_local_assets(
            app_config=app_config, database=database, asset_storage=asset_storage
        ),
        database=database,
    )


class FakeManagedJob(ManagedBackgroundJob):
    """A slot that says whether it runs, and keeps whether it was asked to stop."""

    def __init__(self, kind: JobKind, *, running: bool) -> None:
        super().__init__(kind, NullEventPublisher(), database=unused(Database))
        self._running = running
        self.stopped = False

    @override
    def request_stop(self) -> bool:
        self.stopped = self._running
        return self._running


class FakeBackgroundJobs(BackgroundJobRegistry):
    art_match: FakeManagedJob
    theme_match: FakeManagedJob

    def __init__(self, *, art_running: bool, themes_running: bool) -> None:
        super().__init__(NullEventPublisher(), database=unused(Database))
        self.art_match = FakeManagedJob(JobKind.ASSETS_ART, running=art_running)
        self.theme_match = FakeManagedJob(JobKind.ASSETS_THEMES, running=themes_running)


def _assets_schedule_service_with_jobs(
    background_jobs: BackgroundJobRegistry, *, app_config: Settings, database: Database
) -> AssetsService:
    return _assets_schedule_service(
        background_jobs, app_config=app_config, database=database
    )


async def test_stop_assets_run_stops_only_selected_running_jobs(
    *, app_config: Settings, database: Database
) -> None:
    background_jobs = FakeBackgroundJobs(art_running=True, themes_running=True)
    service = _assets_schedule_service_with_jobs(
        background_jobs, app_config=app_config, database=database
    )

    response = service.stop_run(AssetsStopRequest(art=True, themes=False))

    assert response.status == Status.STOPPING
    assert background_jobs.art_match.stopped
    assert not background_jobs.theme_match.stopped


async def test_stop_assets_run_by_default_stops_all_running_jobs(
    *, app_config: Settings, database: Database
) -> None:
    background_jobs = FakeBackgroundJobs(art_running=True, themes_running=True)
    service = _assets_schedule_service_with_jobs(
        background_jobs, app_config=app_config, database=database
    )

    response = service.stop_run(AssetsStopRequest())

    assert response.status == Status.STOPPING
    assert background_jobs.art_match.stopped
    assert background_jobs.theme_match.stopped


async def test_stop_assets_run_ignores_idle_or_unselected_jobs(
    *, app_config: Settings, database: Database
) -> None:
    background_jobs = FakeBackgroundJobs(art_running=False, themes_running=True)
    service = _assets_schedule_service_with_jobs(
        background_jobs, app_config=app_config, database=database
    )

    response = service.stop_run(AssetsStopRequest(art=True, themes=False))

    assert response.status == Status.IDLE
    assert not background_jobs.art_match.stopped
    assert not background_jobs.theme_match.stopped


async def test_stop_assets_run_reports_no_selection(
    *, app_config: Settings, database: Database
) -> None:
    background_jobs = FakeBackgroundJobs(art_running=True, themes_running=True)
    service = _assets_schedule_service_with_jobs(
        background_jobs, app_config=app_config, database=database
    )

    response = service.stop_run(AssetsStopRequest(art=False, themes=False))

    assert response.status == Status.NO_JOBS_SELECTED
    assert not background_jobs.art_match.stopped
    assert not background_jobs.theme_match.stopped


async def test_stop_assets_run_keeps_downloads_owned_by_other_callers(
    *, app_config: Settings, database: Database
) -> None:
    background_jobs = FakeBackgroundJobs(art_running=False, themes_running=False)
    service = _assets_schedule_service_with_jobs(
        background_jobs, app_config=app_config, database=database
    )

    async with database.write_session() as session:
        session.add(
            served_item(
                id=1,
                media_type=MediaType.MOVIE,
                title="Movie 1",
                server_item_id="item-1",
            )
        )
        session.add(
            served_item(
                id=2,
                media_type=MediaType.MOVIE,
                title="Movie 2",
                server_item_id="item-2",
            )
        )
        session.add(
            DownloadJob(
                id="active-art-job",
                media_item_id=1,
                job_type=JobType.ART,
                art_type=ArtType.POSTER,
                target_url="http://example.com/poster.jpg",
                status=JobStatus.RUNNING,
                created_at=datetime.now(UTC),
            )
        )
        session.add(
            DownloadJob(
                id="active-theme-job",
                media_item_id=2,
                job_type=JobType.THEME,
                target_url="https://youtube.com/watch?v=123",
                status=JobStatus.PENDING,
                created_at=datetime.now(UTC),
            )
        )
        await session.commit()

    response = service.stop_run(AssetsStopRequest(art=True, themes=False))
    assert response.status == Status.IDLE

    async with database.read_session() as session:
        art_job = await session.get(DownloadJob, "active-art-job")
        theme_job = await session.get(DownloadJob, "active-theme-job")
        assert art_job is not None
        assert art_job.status == JobStatus.RUNNING
        assert theme_job is not None
        assert theme_job.status == JobStatus.PENDING

    response = service.stop_run(AssetsStopRequest(art=False, themes=True))
    assert response.status == Status.IDLE

    async with database.read_session() as session:
        theme_job = await session.get(DownloadJob, "active-theme-job")
        assert theme_job is not None
        assert theme_job.status == JobStatus.PENDING


async def test_assets_schedule_crud_validates_names_and_cron(
    *,
    app_config: Settings,
    database: Database,
) -> None:
    service = _assets_schedule_service(app_config=app_config, database=database)

    created = await service.schedules.create(_assets_body(" Nightly assets "))

    assert created.id
    assert created.name == "Nightly assets"
    assert created.enabled is True
    assert created.kind == "assets"
    assert created.config.library_ids == ["1:1"]
    assert created.config.skip_recent_val == 1
    assert created.config.art is not None
    assert created.config.themes is not None

    for duplicate in ("Nightly assets", "NIGHTLY Assets"):
        with pytest.raises(ConflictError, match="already exists"):
            await service.schedules.create(_assets_body(duplicate))
    renamed = await service.schedules.update(created.id, _assets_body("nightly ASSETS"))
    assert renamed.name == "nightly ASSETS"

    with pytest.raises(ValidationError, match="cron_expression"):
        _assets_body("Invalid", cron_expression="not cron")

    updated = await service.schedules.update(
        created.id, _assets_body("Weekend assets", enabled=False, library_id="1:2")
    )

    assert updated.name == "Weekend assets"
    assert updated.enabled is False
    assert updated.config.library_ids == ["1:2"]
    assert not service.schedules.scheduler.job_info(
        f"saved_schedule:{created.id}"
    ).enabled

    await service.schedules.delete(created.id)
    assert await service.schedules.all() == []
    await service.stop()


async def test_a_schedule_whose_commit_fails_is_not_registered(
    monkeypatch: pytest.MonkeyPatch, *, app_config: Settings, database: Database
) -> None:
    service = _assets_schedule_service(app_config=app_config, database=database)
    commit = AsyncSession.commit

    async def fail_commit(_session: AsyncSession) -> None:
        raise SQLAlchemyError("Commit failed")

    monkeypatch.setattr(AsyncSession, "commit", fail_commit)
    with pytest.raises(SQLAlchemyError):
        await service.schedules.create(_assets_body("Nightly assets"))
    monkeypatch.setattr(AsyncSession, "commit", commit)

    assert await service.schedules.all() == []
    assert not service.schedules.scheduler.job_info("saved_schedule:1").enabled
    await service.stop()


@pytest.mark.parametrize(
    ("art", "themes", "expected"),
    [
        (True, False, [("art", "1:1")]),
        (False, True, [("themes", "1:1")]),
        (True, True, [("art", "1:1"), ("themes", "1:1")]),
    ],
)
async def test_assets_schedule_runs_selected_jobs(
    monkeypatch: pytest.MonkeyPatch,
    art: bool,
    themes: bool,
    expected: list[tuple[str, str]],
    *,
    app_config: Settings,
    database: Database,
) -> None:
    service = _assets_schedule_service(app_config=app_config, database=database)
    started: list[tuple[str, str]] = []

    async def fake_run_art(
        _context: JobContext,
        params: ArtRunRequest,
        *_deps: object,
        **_kwargs: object,
    ) -> None:
        started.append(("art", params.library_ids[0]))
        await asyncio.sleep(0)

    async def fake_run_themes(
        _context: JobContext,
        params: ThemeRunRequest,
        *_deps: object,
        **_kwargs: object,
    ) -> None:
        started.append(("themes", params.library_ids[0]))
        await asyncio.sleep(0)

    monkeypatch.setattr(module, "run_art", fake_run_art)
    monkeypatch.setattr(module, "run_themes", fake_run_themes)

    schedule = await service.schedules.create(
        _assets_body("Assets", art=art, themes=themes, library_id="1:1")
    )

    await service.schedules.run_now(schedule.id)
    await asyncio.wait_for(
        service.schedules.wait_for_pending_runs(), timeout=HANG_GUARD
    )

    assert sorted(started) == sorted(expected)
    await service.stop()


async def test_assets_run_now_is_refused_during_a_full_sync(
    *,
    app_config: Settings,
    database: Database,
) -> None:
    background_jobs = BackgroundJobRegistry(NullEventPublisher(), database=database)
    service = _assets_schedule_service(
        background_jobs, app_config=app_config, database=database
    )
    sync = ManagedBackgroundJob(JobKind.SYNC, NullEventPublisher(), database=database)
    release = asyncio.Event()

    async def hold(_context: JobContext) -> None:
        await release.wait()

    assert background_jobs.library_gate.start("sync", sync, hold)

    with pytest.raises(ConflictError, match="Wait for full sync to finish"):
        service.start_run(AssetsRequest(library_ids=["1:1"], art=AssetsArtConfig()))

    assert background_jobs.art_match.running is False
    release.set()
    await sync.wait_idle()


async def test_assets_run_now_starts_each_selected_job_once(
    monkeypatch: pytest.MonkeyPatch, *, app_config: Settings, database: Database
) -> None:
    release = asyncio.Event()

    async def hold(*_args: object, **_kwargs: object) -> None:
        await release.wait()

    monkeypatch.setattr(module, "run_art", hold)
    monkeypatch.setattr(module, "run_themes", hold)
    service = _assets_schedule_service(app_config=app_config, database=database)
    both = _assets_body("Both").config

    first = service.start_run(both)
    second = service.start_run(both)

    assert (first.art, first.themes) == ("started", "started")
    assert (second.art, second.themes) == ("already_running", "already_running")
    release.set()
    for job in (service.background_jobs.art_match, service.background_jobs.theme_match):
        await job.wait_idle()


async def test_a_scheduled_assets_run_says_what_it_waits_for(
    monkeypatch: pytest.MonkeyPatch, *, app_config: Settings, database: Database
) -> None:
    async def finish(*_args: object, **_kwargs: object) -> None:
        return None

    monkeypatch.setattr(module, "run_art", finish)
    monkeypatch.setattr(module, "run_themes", finish)
    publisher = RecordingPublisher()
    jobs = BackgroundJobRegistry(publisher, database=database)
    service = _assets_schedule_service(
        jobs, app_config=app_config, database=database, publisher=publisher
    )
    sync = ManagedBackgroundJob(JobKind.SYNC, NullEventPublisher(), database=database)
    release = asyncio.Event()

    async def hold(_context: JobContext) -> None:
        await release.wait()

    assert jobs.library_gate.start("sync", sync, hold)
    schedule = await service.schedules.create(_assets_body("Waiting"))

    async def waits() -> bool:
        return bool((await service.schedules.all())[0].waiting_for)

    await service.schedules.run_now(schedule.id)
    async with asyncio.timeout(HANG_GUARD):
        await publisher.wait_until(waits)
        release.set()
        await service.schedules.wait_for_pending_runs()

    assert (await service.schedules.all())[0].waiting_for is None
    await service.stop()
