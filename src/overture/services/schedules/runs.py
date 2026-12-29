"""Runs of the saved schedules of one kind, one at a time in the order they fell due."""

lazy import asyncio
lazy import contextlib
lazy import logging
lazy from collections.abc import Awaitable, Callable, Iterable, Mapping
lazy from dataclasses import dataclass, replace
lazy from typing import Any

lazy from overture.db.models.saved_schedule import SavedSchedule
lazy from overture.db.session import Database
lazy from overture.domain import JobOutcome, LifecycleStatus, ScheduleKind
lazy from overture.jobs.registry import WaitReporter
lazy from overture.schemas.jobs import JobEvent
lazy from overture.schemas.schedules import ScheduleRunStatus, ScheduleRunSummary
lazy from overture.utils.errors import ConflictError
lazy from overture.utils.time import utc_now

logger = logging.getLogger(__name__)


@dataclass(slots=True, frozen=True)
class ScheduleRunResult:
    """What one run of a schedule leaves behind."""

    summary: ScheduleRunSummary
    #: The schedule's new state, or ``None`` to keep the state it had.
    state: dict[str, Any] | None = None


#: Runs a schedule to completion. The reporter is told what the run waits for,
#: and ``None`` once it runs. Last comes the schedule's name when its cron
#: starts the run; one started by hand is not named after its schedule.
type ScheduleRunner = Callable[
    [SavedSchedule, WaitReporter, str | None], Awaitable[ScheduleRunResult]
]


def job_run_summary(
    runs: Iterable[JobEvent | None],
    counters: Mapping[JobOutcome, str],
) -> ScheduleRunSummary:
    """Summarise the terminal events of the jobs one scheduled run ran.

    *counters* maps an outcome to the name its targets are shown under; the
    jobs' targets are added up, the run lasts from the first start to the last
    end, and it failed when any job did or its end could not be stored.
    """
    every = list(runs)
    ended = [run for run in every if run is not None]
    ends = [end for run in ended if (end := run.finished_at)]
    duration = (
        (max(ends) - min(run.started_at for run in ended)).total_seconds()
        if ends
        else None
    )
    counts = {
        name: total
        for outcome, name in counters.items()
        if (total := sum(run.log_targets.get(outcome, 0) for run in ended))
    }
    return ScheduleRunSummary(
        duration_seconds=None if duration is None else round(duration, 2),
        counts=counts,
        failed=len(ended) < len(every)
        or any(run.status is LifecycleStatus.FAILED for run in ended),
    )


@dataclass(slots=True, frozen=True)
class _ActiveRun:
    schedule_id: int
    name: str
    waiting_for: str | None = None


@dataclass(slots=True, frozen=True)
class _QueuedRun:
    schedule_id: int
    by_hand: bool


class ScheduleRuns:
    """Queues and runs the schedules of one kind."""

    def __init__(
        self,
        kind: ScheduleKind,
        run: ScheduleRunner,
        *,
        changed: Callable[[], None],
        database: Database,
    ) -> None:
        """*changed* is told whenever what a run does changes."""
        self._label = f"{kind.capitalize()} schedule"
        self._run = run
        self._changed = changed
        self._database = database
        self._queue: asyncio.Queue[_QueuedRun] = asyncio.Queue()
        self._pending: set[int] = set()
        self._active: _ActiveRun | None = None
        self._worker: asyncio.Task[None] | None = None

    @property
    def healthy(self) -> bool:
        """Whether queued runs are still being processed."""
        return self._worker is not None and not self._worker.done()

    def start(self) -> None:
        """Start running what is queued."""
        self._worker = asyncio.create_task(self._work())

    async def stop(self) -> None:
        """Take no more runs, and cancel the one in progress."""
        worker, self._worker = self._worker, None
        if worker is not None:
            worker.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await worker

    async def wait_for_pending_runs(self) -> None:
        """Wait until every queued run has finished processing."""
        await self._queue.join()

    def enqueue(self, schedule_id: int, *, by_hand: bool) -> None:
        """Queue a run of the schedule, unless one is queued already.

        Raises:
            ConflictError: When schedules are stopping.
            RuntimeError: When queued runs are not processed any more.
        """
        if self._worker is None:
            raise ConflictError("Schedules are stopping")
        if self._worker.done():
            raise RuntimeError(f"{self._label} worker unavailable")
        if schedule_id not in self._pending:
            self._pending.add(schedule_id)
            self._queue.put_nowait(_QueuedRun(schedule_id, by_hand))
            self._changed()

    def view(self, schedule_id: int) -> tuple[ScheduleRunStatus, str | None]:
        """Return what the queue is doing with *schedule_id*, and why it waits."""
        active = self._active
        if active is not None and active.schedule_id == schedule_id:
            if active.waiting_for:
                return "waiting", active.waiting_for
            return "running", None
        if schedule_id in self._pending:
            return "queued", active.name if active is not None else None
        return "idle", None

    def _report(self, waiting_for: str | None) -> None:
        """Record what the active run waits for; ``None`` means it runs."""
        active = self._active
        if active is not None and active.waiting_for != waiting_for:
            self._active = replace(active, waiting_for=waiting_for)
            self._changed()

    async def _work(self) -> None:
        while True:
            item = await self._queue.get()
            self._pending.discard(item.schedule_id)
            try:
                await self._run_saved(item)
            except Exception:
                logger.exception("%s %s failed", self._label, item.schedule_id)
            finally:
                self._active = None
                self._changed()
                self._queue.task_done()

    async def _run_saved(self, item: _QueuedRun) -> None:
        async with self._database.read_session() as session:
            schedule = await session.get(SavedSchedule, item.schedule_id)
        if schedule is None or not (item.by_hand or schedule.enabled):
            return
        self._active = _ActiveRun(item.schedule_id, schedule.name)
        self._changed()
        result = await self._run(
            schedule, self._report, None if item.by_hand else schedule.name
        )
        async with self._database.write_session() as session:
            schedule = await session.get(SavedSchedule, item.schedule_id)
            if schedule is not None:
                schedule.last_run_at = utc_now()
                schedule.last_run_summary = result.summary.model_dump(mode="json")
                if result.state is not None:
                    schedule.state = result.state
                session.add(schedule)
