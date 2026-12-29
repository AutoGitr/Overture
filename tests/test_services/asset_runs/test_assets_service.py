"""Assets runs: which jobs one starts, by hand or for a schedule."""

lazy import asyncio
lazy from unittest.mock import AsyncMock

lazy import pytest

lazy from overture.config import Settings
lazy from overture.db.session import Database
lazy from overture.domain import JobKind, JobOutcome, ScheduleKind
lazy from overture.jobs.registry import Jobs
lazy from overture.jobs.runner import ManagedJob
lazy from overture.schemas.asset_runs import (
    ArtRunRequest,
    AssetsArtConfig,
    AssetsRequest,
    AssetsThemeConfig,
    ThemeRunRequest,
)
lazy from overture.services.asset_runs.run import AssetRuns
lazy from overture.services.assets import AssetsService
lazy from tests.helpers.asset_run_helpers import make_asset_runs
lazy from tests.helpers.publishers import NullEventPublisher
lazy from tests.helpers.schedules import saved_schedule
lazy from tests.helpers.waits import HANG_GUARD

ART, THEMES = AssetsArtConfig(), AssetsThemeConfig()


@pytest.fixture
def jobs(database: Database) -> Jobs:
    return Jobs(NullEventPublisher(), database=database)


@pytest.fixture
def service(jobs: Jobs, app_config: Settings, database: Database) -> AssetsService:
    return AssetsService(
        jobs=jobs, runs=make_asset_runs(app_config=app_config, database=database)
    )


@pytest.mark.parametrize(
    ("config", "expected"),
    [
        (AssetsRequest(library_ids=["1:1"], art=ART), ["art"]),
        (AssetsRequest(library_ids=["1:1"], themes=THEMES), ["themes"]),
        (AssetsRequest(library_ids=["1:1"], art=ART, themes=THEMES), ["art", "themes"]),
    ],
)
async def test_a_schedule_runs_the_jobs_it_selects_and_adds_up_what_they_did(
    monkeypatch: pytest.MonkeyPatch,
    config: AssetsRequest,
    expected: list[str],
    service: AssetsService,
) -> None:
    started: list[str] = []

    async def record(
        _runs: AssetRuns, job: ManagedJob, params: ArtRunRequest | ThemeRunRequest
    ) -> None:
        assert params.library_ids == ["1:1"]
        started.append("art" if isinstance(params, ArtRunRequest) else "themes")
        await job.report(JobOutcome.QUEUED, "Alien", "from TMDB")

    monkeypatch.setattr(AssetRuns, "run", record)

    ran = await service.run_schedule(
        saved_schedule(ScheduleKind.ASSETS, config), lambda _waiting_for: None, None
    )

    assert sorted(started) == expected
    assert ran.summary.counts == {"queued": len(expected)}


async def test_assets_run_now_starts_each_selected_job_once(
    monkeypatch: pytest.MonkeyPatch, jobs: Jobs, service: AssetsService
) -> None:
    release = asyncio.Event()

    async def hold(*_args: object, **_kwargs: object) -> None:
        await release.wait()

    monkeypatch.setattr(AssetRuns, "run", hold)
    both = AssetsRequest(library_ids=["1:1"], art=ART, themes=THEMES)

    first = service.start_run(both)
    second = service.start_run(both)

    assert (first.art, first.themes) == ("started", "started")
    assert (second.art, second.themes) == ("already_running", "already_running")
    release.set()
    for kind in (JobKind.ASSETS_ART, JobKind.ASSETS_THEMES):
        await jobs[kind].wait_idle()


async def test_a_scheduled_assets_run_says_what_it_waits_for(
    monkeypatch: pytest.MonkeyPatch, jobs: Jobs, service: AssetsService
) -> None:
    monkeypatch.setattr(AssetRuns, "run", AsyncMock())
    release = asyncio.Event()
    waits: list[str | None] = []

    def report(waiting_for: str | None) -> None:
        waits.append(waiting_for)
        release.set()

    assert jobs.start(JobKind.SYNC, lambda _job: release.wait())
    both = AssetsRequest(library_ids=["1:1"], art=ART, themes=THEMES)
    async with asyncio.timeout(HANG_GUARD):
        await service.run_schedule(
            saved_schedule(ScheduleKind.ASSETS, both), report, None
        )

    # Both jobs wait for the same sync, which is named once.
    assert waits[0] == JobKind.SYNC.label
    assert waits[-1] is None
