"""How a scheduled run's jobs are summarised for its schedule."""

lazy import asyncio
lazy from collections.abc import Callable
lazy from typing import Any, override

lazy import pytest

lazy from overture.config import Settings
lazy from overture.db.session import Database
lazy from overture.domain import JobOutcome, ScheduleKind
lazy from overture.jobs.gate import WaitReporter
lazy from overture.jobs.slot import JobSnapshot
lazy from overture.schemas.schedules import ScheduleRunSummary
lazy from overture.schemas.sync import (
    SyncScheduleConfig,
    SyncScheduleResponse,
    SyncScheduleWrite,
)
lazy from overture.services.schedules.named import (
    Attribution,
    NamedSchedule,
    NamedSchedules,
    ScheduleRunResult,
    job_run_summary,
)
lazy from overture.services.schedules.scheduler import SchedulerService
lazy from overture.utils.errors import ConflictError
lazy from tests.helpers.publishers import NullEventPublisher
lazy from tests.helpers.runtime_helpers import job_event
lazy from tests.helpers.waits import HANG_GUARD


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
            JobSnapshot("assets.art.failed", job_event("assets.art.failed", art)),
            None,
            JobSnapshot(
                "assets.themes.completed", job_event("assets.themes.completed", themes)
            ),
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


def test_job_run_summary_of_jobs_that_never_ran_is_empty() -> None:
    assert (
        job_run_summary([None], {JobOutcome.QUEUED: "queued"}) == ScheduleRunSummary()
    )


class RefusingPublisher(NullEventPublisher):
    @override
    async def broadcast(
        self,
        event: str,
        payload: Any = None,
        *,
        before_publish: Callable[[str, Any], None] | None = None,
    ) -> None:
        raise RuntimeError("the hub is closed")


type SyncSchedules = NamedSchedules[SyncScheduleConfig, SyncScheduleResponse]


class Runs:
    """The runs a test's schedules made, each held until it is released."""

    def __init__(self) -> None:
        self.names: list[str] = []
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.error: BaseException | None = None

    async def __call__(
        self,
        schedule: NamedSchedule[SyncScheduleConfig],
        report: WaitReporter,
        _attribution: Attribution,
    ) -> ScheduleRunResult:
        self.names.append(schedule.name)
        report(None)
        self.started.set()
        await self.release.wait()
        if self.error is not None:
            raise self.error
        return ScheduleRunResult(ScheduleRunSummary())


def _schedules(
    runs: Runs,
    *,
    app_config: Settings,
    database: Database,
    publisher: NullEventPublisher | None = None,
) -> SyncSchedules:
    return NamedSchedules(
        ScheduleKind.SYNC,
        config_model=SyncScheduleConfig,
        response_model=SyncScheduleResponse,
        run=runs,
        scheduler=SchedulerService(app_config=app_config),
        publisher=publisher or NullEventPublisher(),
        app_config=app_config,
        database=database,
    )


async def _saved(schedules: SyncSchedules, name: str) -> int:
    write = SyncScheduleWrite(
        name=name, cron_expression="0 4 * * *", config=SyncScheduleConfig()
    )
    return (await schedules.create(write)).id


async def test_a_schedule_deleted_while_queued_or_running_leaves_nothing(
    *, app_config: Settings, database: Database
) -> None:
    runs = Runs()
    schedules = _schedules(runs, app_config=app_config, database=database)
    await schedules.start()
    first, second = (
        await _saved(schedules, "First"),
        await _saved(schedules, "Second"),
    )
    async with asyncio.timeout(HANG_GUARD):
        await schedules.run_now(first)
        await runs.started.wait()
        # A schedule waits in the queue once, however often it is run.
        await schedules.run_now(second)
        await schedules.run_now(second)
        assert [row.run_status for row in await schedules.all()] == [
            "running",
            "queued",
        ]
        await schedules.delete(first)
        await schedules.delete(second)
        runs.release.set()
        await schedules.wait_for_pending_runs()
    await schedules.stop()

    assert runs.names == ["First"]
    assert await schedules.all() == []


async def test_stopped_schedules_queue_no_run(
    caplog: pytest.LogCaptureFixture, *, app_config: Settings, database: Database
) -> None:
    schedules = _schedules(
        Runs(), app_config=app_config, database=database, publisher=RefusingPublisher()
    )
    await schedules.start()
    schedule_id = await _saved(schedules, "Nightly")
    await schedules.stop()

    with pytest.raises(ConflictError, match="are stopping"):
        await schedules.run_now(schedule_id)
    with pytest.raises(ConflictError, match="are stopping"):
        await schedules.scheduler.trigger_job(f"saved_schedule:{schedule_id}")
    # Saving stands when clients cannot be told of it.
    assert "Could not announce" in caplog.text


async def test_schedules_whose_worker_was_cancelled_say_so(
    *, app_config: Settings, database: Database
) -> None:
    runs = Runs()
    runs.error = asyncio.CancelledError()
    runs.release.set()
    schedules = _schedules(runs, app_config=app_config, database=database)
    await schedules.start()
    schedule_id = await _saved(schedules, "Nightly")
    async with asyncio.timeout(HANG_GUARD):
        await schedules.run_now(schedule_id)
        await schedules.wait_for_pending_runs()
        await asyncio.sleep(0)

    assert not schedules.healthy
    with pytest.raises(RuntimeError, match="worker unavailable"):
        await schedules.run_now(schedule_id)
    await schedules.stop()
