"""Saved schedules, their queued runs, and how a run is summarised."""

lazy import asyncio
lazy from collections.abc import Callable
lazy from contextlib import AbstractAsyncContextManager
lazy from functools import partial

lazy import pytest
lazy from pydantic import ValidationError
lazy from sqlalchemy.exc import SQLAlchemyError
lazy from sqlmodel.ext.asyncio.session import AsyncSession

lazy from overture.config import Settings
lazy from overture.db.models.saved_schedule import SavedSchedule
lazy from overture.db.session import Database
lazy from overture.domain import JobOutcome, ScheduleKind
lazy from overture.jobs.registry import WaitReporter
lazy from overture.schemas.asset_runs import AssetsArtConfig, AssetsRequest
lazy from overture.schemas.schedules import (
    AssetsScheduleWrite,
    ScheduleRunSummary,
    SyncScheduleWrite,
)
lazy from overture.schemas.sync import SyncScheduleConfig
lazy from overture.services.schedules.named import NamedSchedules
lazy from overture.services.schedules.runs import ScheduleRunResult, job_run_summary
lazy from overture.utils.errors import ConflictError, NotFoundError
lazy from tests.helpers.runtime_helpers import (
    NoopProviderRegistry,
    RecordingPublisher,
    job_event,
)
lazy from tests.helpers.schedules import ManualScheduler, named_schedules
lazy from tests.helpers.waits import HANG_GUARD


@pytest.fixture
def schedules_of(
    app_config: Settings, database: Database
) -> Callable[..., AbstractAsyncContextManager[NamedSchedules]]:
    return partial(named_schedules, app_config=app_config, database=database)


def test_job_run_summary_adds_up_jobs_and_spans_their_run() -> None:
    art = {
        "started_at": "2026-10-27T03:00:00+00:00",
        "finished_at": "2026-10-27T03:00:30+00:00",
        "log_targets": {"Queued": 3, "Error": 1},
    }
    themes = {
        "started_at": "2026-10-27T03:00:05+00:00",
        "finished_at": "2026-10-27T03:01:00+00:00",
        "log_targets": {"Queued": 2},
    }

    summary = job_run_summary(
        [
            job_event("assets_art.failed", art),
            job_event("assets_themes.completed", themes),
        ],
        {
            JobOutcome.QUEUED: "queued",
            JobOutcome.SKIPPED: "skipped",
            JobOutcome.ERROR: "errors",
        },
    )

    assert summary == ScheduleRunSummary(
        duration_seconds=60.0, counts={"queued": 5, "errors": 1}, failed=True
    )


def test_a_run_without_an_ending_counts_as_failed() -> None:
    assert job_run_summary([None], {JobOutcome.QUEUED: "queued"}) == ScheduleRunSummary(
        failed=True
    )


class Runs:
    """The runs a test's schedules made, each held until it is released."""

    def __init__(self) -> None:
        #: Each run's schedule, and the name it was given.
        self.made: list[tuple[str, str | None]] = []
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.waits_for: str | None = None
        self.result = ScheduleRunResult(ScheduleRunSummary())
        self.error: BaseException | None = None

    async def __call__(
        self, schedule: SavedSchedule, report: WaitReporter, name: str | None
    ) -> ScheduleRunResult:
        self.made.append((schedule.name, name))
        report(self.waits_for)
        self.started.set()
        await self.release.wait()
        if self.error is not None:
            raise self.error
        return self.result


@pytest.fixture
def runs() -> Runs:
    return Runs()


def _sync(
    name: str = "Nightly", *, cron_expression: str = "0 4 * * *", enabled: bool = True
) -> SyncScheduleWrite:
    return SyncScheduleWrite(
        kind=ScheduleKind.SYNC,
        name=name,
        enabled=enabled,
        cron_expression=cron_expression,
        config=SyncScheduleConfig(),
    )


def _assets(name: str = "Nightly") -> AssetsScheduleWrite:
    return AssetsScheduleWrite(
        kind=ScheduleKind.ASSETS,
        name=name,
        cron_expression="0 3 * * *",
        config=AssetsRequest(library_ids=["1:1"], art=AssetsArtConfig()),
    )


async def _statuses(schedules: NamedSchedules) -> list[tuple[str, str | None]]:
    return [(row.run_status, row.waiting_for) for row in await schedules.all()]


async def test_a_schedule_is_saved_registered_changed_and_deleted(
    schedules_of: Callable[..., AbstractAsyncContextManager[NamedSchedules]], runs: Runs
) -> None:
    async with schedules_of(runs) as schedules:
        created = await schedules.create(_sync(" Nightly  sync "))
        assert (created.name, created.enabled) == ("Nightly sync", True)
        assert created.next_run is not None
        # Each kind has names of its own, and a case is no difference.
        other = await schedules.create(_assets("Nightly sync"))
        with pytest.raises(ConflictError, match="already exists"):
            await schedules.create(_sync("NIGHTLY sync"))
        with pytest.raises(ValidationError, match="cron_expression"):
            _sync(cron_expression="not cron")

        renamed = await schedules.update(created.id, _sync("nightly SYNC"))
        assert renamed.name == "nightly SYNC"
        disabled = await schedules.update(created.id, _sync(enabled=False))
        assert (disabled.enabled, disabled.next_run) == (False, None)
        with pytest.raises(NotFoundError):
            await schedules.update(other.id, _sync())
        assert [row.kind for row in await schedules.all()] == ["sync", "assets"]

        await schedules.delete(created.id)
        with pytest.raises(NotFoundError):
            await schedules.run_now(created.id)
        assert await schedules.all() == [other]


async def test_a_schedule_whose_commit_fails_is_not_registered(
    schedules_of: Callable[..., AbstractAsyncContextManager[NamedSchedules]],
    monkeypatch: pytest.MonkeyPatch,
    runs: Runs,
    *,
    app_config: Settings,
) -> None:
    async def fail_commit(_session: AsyncSession) -> None:
        raise SQLAlchemyError("Commit failed")

    scheduler = ManualScheduler(app_config=app_config)
    async with schedules_of(runs, scheduler=scheduler) as schedules:
        with monkeypatch.context() as patched:
            patched.setattr(AsyncSession, "commit", fail_commit)
            with pytest.raises(SQLAlchemyError):
                await schedules.create(_sync())

        assert await schedules.all() == []
        assert scheduler.next_run("saved_schedule:1") is None


async def test_a_sync_schedule_needs_a_media_server(
    schedules_of: Callable[..., AbstractAsyncContextManager[NamedSchedules]], runs: Runs
) -> None:
    async with schedules_of(runs) as schedules:
        sync = await schedules.create(_sync())
    async with schedules_of(
        runs, provider_registry=NoopProviderRegistry()
    ) as schedules:
        assets = await schedules.create(_assets())
        for refused in (
            schedules.create(_sync("Other")),
            schedules.update(sync.id, _sync("Other")),
            schedules.run_now(sync.id),
        ):
            with pytest.raises(ConflictError, match="No media server"):
                await refused
        assert await schedules.all() == [assets]


async def test_a_queued_schedule_says_what_it_waits_for_and_keeps_what_it_did(
    schedules_of: Callable[..., AbstractAsyncContextManager[NamedSchedules]], runs: Runs
) -> None:
    publisher = RecordingPublisher()
    runs.waits_for = "Renamer scan"
    runs.result = ScheduleRunResult(
        ScheduleRunSummary(counts={"added": 1}), {"checkpoints": {}}
    )
    async with (
        schedules_of(runs, publisher=publisher) as schedules,
        asyncio.timeout(HANG_GUARD),
    ):
        first = await schedules.create(_sync("First"))
        second = await schedules.create(_sync("Second"))
        await schedules.run_now(first.id)
        await runs.started.wait()
        await schedules.run_now(second.id)
        assert await _statuses(schedules) == [
            ("waiting", "Renamer scan"),
            ("queued", "First"),
        ]
        announced = publisher.names().count("schedules.changed")

        runs.release.set()
        await schedules.wait_for_pending_runs()

        assert await _statuses(schedules) == [("idle", None), ("idle", None)]
        assert publisher.names().count("schedules.changed") > announced
        [last_run, _] = [row.last_run for row in await schedules.all()]
        assert last_run == runs.result.summary


async def test_only_a_run_its_cron_starts_is_named_after_its_schedule(
    schedules_of: Callable[..., AbstractAsyncContextManager[NamedSchedules]],
    runs: Runs,
    *,
    app_config: Settings,
) -> None:
    runs.release.set()
    scheduler = ManualScheduler(app_config=app_config)
    async with schedules_of(runs) as schedules:
        nightly = await schedules.create(_sync())
    # A saved schedule is registered as Overture starts.
    async with (
        schedules_of(runs, scheduler=scheduler) as schedules,
        asyncio.timeout(HANG_GUARD),
    ):
        await scheduler.run(f"saved_schedule:{nightly.id}")
        await schedules.wait_for_pending_runs()
        await schedules.run_now(nightly.id)
        await schedules.wait_for_pending_runs()

    assert runs.made == [("Nightly", "Nightly"), ("Nightly", None)]


async def test_a_schedule_deleted_while_queued_or_running_leaves_nothing(
    schedules_of: Callable[..., AbstractAsyncContextManager[NamedSchedules]], runs: Runs
) -> None:
    async with (
        schedules_of(runs) as schedules,
        asyncio.timeout(HANG_GUARD),
    ):
        first = await schedules.create(_sync("First"))
        second = await schedules.create(_sync("Second"))
        await schedules.run_now(first.id)
        await runs.started.wait()
        # A schedule waits in the queue once, however often it is run.
        await schedules.run_now(second.id)
        await schedules.run_now(second.id)
        assert await _statuses(schedules) == [("running", None), ("queued", "First")]
        await schedules.delete(first.id)
        await schedules.delete(second.id)
        runs.release.set()
        await schedules.wait_for_pending_runs()

        # Only the first had started; the second was gone when its turn came.
        assert [name for name, _ in runs.made] == ["First"]
        assert await schedules.all() == []


async def test_a_run_that_fails_leaves_the_schedule_ready_for_the_next(
    schedules_of: Callable[..., AbstractAsyncContextManager[NamedSchedules]], runs: Runs
) -> None:
    runs.error = OSError("disk full")
    runs.release.set()
    async with schedules_of(runs) as schedules:
        nightly = await schedules.create(_sync())
        await schedules.run_now(nightly.id)
        await schedules.wait_for_pending_runs()
        assert await _statuses(schedules) == [("idle", None)]
        assert schedules.healthy


async def test_stopped_schedules_queue_no_run(
    schedules_of: Callable[..., AbstractAsyncContextManager[NamedSchedules]],
    runs: Runs,
    *,
    app_config: Settings,
) -> None:
    scheduler = ManualScheduler(app_config=app_config)
    async with schedules_of(runs, scheduler=scheduler) as schedules:
        nightly = await schedules.create(_sync())

    # A start that failed partway stops what never started.
    await schedules.stop()
    with pytest.raises(ConflictError, match="are stopping"):
        await schedules.run_now(nightly.id)
    with pytest.raises(ConflictError, match="are stopping"):
        await scheduler.run(f"saved_schedule:{nightly.id}")


async def test_schedules_whose_worker_was_cancelled_say_so(
    schedules_of: Callable[..., AbstractAsyncContextManager[NamedSchedules]], runs: Runs
) -> None:
    runs.error = asyncio.CancelledError()
    runs.release.set()
    async with (
        schedules_of(runs) as schedules,
        asyncio.timeout(HANG_GUARD),
    ):
        nightly = await schedules.create(_sync())
        await schedules.run_now(nightly.id)
        await schedules.wait_for_pending_runs()
        await asyncio.sleep(0)

        assert not schedules.healthy
        with pytest.raises(RuntimeError, match="worker unavailable"):
            await schedules.run_now(nightly.id)
