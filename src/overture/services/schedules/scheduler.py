"""The application-owned scheduler and its job registration API."""

lazy import asyncio
lazy import logging
lazy from collections.abc import Callable, Coroutine
lazy from dataclasses import dataclass
lazy from datetime import UTC, datetime, timedelta
lazy from typing import Any

lazy from overture.config import Settings
lazy from overture.utils.cron import next_run_after, validate_cron_expression
lazy from overture.utils.time import utc_now

logger = logging.getLogger(__name__)


#: How late a run may start, after a pause of the process or its host.
_GRACE = timedelta(minutes=5)


@dataclass(slots=True)
class ScheduledJob:
    """An in-memory registered job."""

    job_id: str
    func: Callable[[], Coroutine[Any, Any, None]]
    cron_expression: str
    next_run: datetime


class SchedulerService:
    """Runs registered jobs on their cron expressions, each one at a time."""

    def __init__(self, *, app_config: Settings) -> None:
        """Create the scheduler without starting it."""
        self._app_config = app_config
        self._jobs: dict[str, ScheduledJob] = {}
        self._closed = False
        self._callbacks: dict[str, asyncio.Task[None]] = {}
        self._wake_event = asyncio.Event()
        self._runner_task: asyncio.Task[None] | None = None

    @property
    def running(self) -> bool:
        """Whether the scheduler is accepting and running jobs."""
        return (
            not self._closed
            and self._runner_task is not None
            and not self._runner_task.done()
        )

    def start(self) -> None:
        """Start the scheduler once every feature has registered its jobs."""
        if self._closed:
            raise RuntimeError("Scheduler is closed")
        if self._runner_task is None or self._runner_task.done():
            self._runner_task = asyncio.create_task(
                self._run_loop(), name="overture-scheduler-loop"
            )
            logger.debug("Scheduler started")

    async def stop(self) -> None:
        """Reject new callbacks and drain every callback already entered."""
        self._closed = True
        callbacks = list(self._callbacks.values())
        if self._runner_task is not None:
            callbacks.append(self._runner_task)
        self._runner_task = None
        for task in callbacks:
            task.cancel()
        failures: list[Exception] = []
        for outcome in await asyncio.gather(*callbacks, return_exceptions=True):
            if isinstance(outcome, Exception):
                failures.append(outcome)
                logger.error(
                    "A scheduled task failed during shutdown", exc_info=outcome
                )
        if failures:
            raise RuntimeError("Scheduled callback failed during shutdown") from (
                failures[0]
            )
        logger.debug("Scheduler stopped")

    def set_cron_job(
        self,
        job_id: str,
        name: str,
        *,
        enabled: bool,
        func: Callable[[], Coroutine[Any, Any, None]],
        cron_expression: str,
    ) -> None:
        """Register or disable one cron job, which the log calls *name*."""
        if self._closed:
            raise RuntimeError("Scheduler is closed")
        if not enabled:
            self.remove_job(job_id)
            logger.info("%s disabled", name)
            return

        normalized = validate_cron_expression(cron_expression)
        self._jobs[job_id] = ScheduledJob(
            job_id=job_id,
            func=func,
            cron_expression=normalized,
            next_run=self._run_after(normalized, utc_now()),
        )
        self._wake_event.set()
        logger.info("%s scheduled (%s)", name, normalized)

    def remove_job(self, job_id: str) -> None:
        """Remove a scheduled job if present."""
        if self._jobs.pop(job_id, None) is not None:
            self._wake_event.set()

    def next_run(self, job_id: str) -> datetime | None:
        """Return when a job runs next, or ``None`` when it is not scheduled."""
        job = self._jobs.get(job_id)
        return None if job is None else job.next_run

    def _run_after(self, cron_expression: str, moment: datetime) -> datetime:
        return next_run_after(
            cron_expression, moment, tz=self._app_config.tzinfo
        ).astimezone(UTC)

    def _dispatch(self, job: ScheduledJob) -> None:
        """Start a due job, unless its last run is still going."""
        if job.job_id in self._callbacks:
            return
        task = asyncio.create_task(job.func(), name=f"scheduler-job-{job.job_id}")
        self._callbacks[job.job_id] = task

        def on_done(ended: asyncio.Task[None]) -> None:
            del self._callbacks[job.job_id]
            if ended.cancelled():
                return
            exc = ended.exception()
            if exc is not None and not self._closed:
                logger.error("Scheduled task %s failed", job.job_id, exc_info=exc)

        task.add_done_callback(on_done)

    async def _run_loop(self) -> None:
        while True:
            self._wake_event.clear()
            now = utc_now()
            for job in self._jobs.values():
                if job.next_run > now:
                    continue
                # A run missed by more than the grace period is left out.
                window = now - _GRACE - timedelta(microseconds=1)
                due = self._run_after(job.cron_expression, window)
                job.next_run = self._run_after(job.cron_expression, now)
                if due <= now:
                    self._dispatch(job)

            earliest = min((job.next_run for job in self._jobs.values()), default=None)
            # Recheck wall-clock time after clock corrections or system suspend.
            timeout = (
                min(60.0, max(0.0, (earliest - utc_now()).total_seconds()))
                if earliest is not None
                else None
            )
            try:
                async with asyncio.timeout(timeout):
                    await self._wake_event.wait()
            except TimeoutError:
                pass
