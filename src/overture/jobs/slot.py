"""Where one kind of job runs, and what its latest run came to."""

lazy import asyncio
lazy import logging
lazy from contextlib import suppress

lazy from sqlmodel import col, update

lazy from overture.db.models.job_result import JobRun
lazy from overture.db.session import Database
lazy from overture.domain import JobKind, JobOutcome, LifecycleStatus
lazy from overture.jobs.lifecycle import INTERRUPTED_MESSAGE
lazy from overture.jobs.progress_log import log_entry
lazy from overture.jobs.runner import JobBody, ManagedJob
lazy from overture.schemas.jobs import JobEvent
lazy from overture.utils.errors import ConflictError
lazy from overture.utils.failures import (
    EXPECTED_ERRORS,
    UNEXPECTED_FAILURE,
    failure_reason,
)
lazy from overture.utils.text import sentence_case
lazy from overture.utils.threads import finish
lazy from overture.utils.waiting import background_context
lazy from overture.ws.events import EventPublisher

logger = logging.getLogger(__name__)


class JobSlot:
    """Runs one kind of job, one run at a time.

    The slot owns what clients depend on: a run publishes its start and exactly
    one terminal event, however its body ends, and the slot always frees.
    """

    def __init__(
        self, kind: JobKind, publisher: EventPublisher, *, database: Database
    ) -> None:
        self.kind = kind
        self.name = kind.label
        #: The latest run, and the task it runs in, which returns its last event.
        self.job: ManagedJob | None = None
        self.task: asyncio.Task[JobEvent | None] | None = None
        #: The latest run's latest event, until the result is cleared.
        self.latest: JobEvent | None = None
        self._publisher = publisher
        self._database = database
        self._closed = False

    @property
    def running(self) -> bool:
        """Whether a run is under way."""
        return self.task is not None and not self.task.done()

    async def wait_idle(self) -> None:
        """Wait until no run is under way."""
        if self.task is not None:
            await asyncio.wait([self.task])

    def start(
        self, body: JobBody, *, schedule: str | None = None
    ) -> asyncio.Task[JobEvent | None] | None:
        """Start a run and return its task, or ``None`` while one is running.

        *schedule* names the saved schedule that starts it, if one does.
        """
        if self._closed:
            raise ConflictError(f"{self.name} is stopping")
        if self.running:
            return None
        self.latest = None
        self.job = ManagedJob(
            self.kind,
            self._publisher,
            database=self._database,
            remember=self.remember,
            schedule=schedule,
        )
        self.task = asyncio.create_task(
            self._run(self.job, body), context=background_context()
        )
        return self.task

    def stop(self) -> bool:
        """Stop the run under way, and return whether there was one."""
        if self.task is None or self.task.done():
            return False
        # Cancelled again, it could not finish what the first one has it undo.
        if not self.task.cancelling():
            self.task.cancel()
        return True

    async def shutdown(self) -> None:
        """Take no more runs, stop the one under way and wait for its end."""
        self._closed = True
        self.stop()
        await self.wait_idle()

    async def _run(self, job: ManagedJob, body: JobBody) -> JobEvent | None:
        """Run *body* and return the run's last event, ``None`` if it has none."""
        status = LifecycleStatus.COMPLETED
        error: str | None = None
        try:
            await job.publish(LifecycleStatus.STARTED)
            await body(job)
        except asyncio.CancelledError:
            status = LifecycleStatus.STOPPED
            error = INTERRUPTED_MESSAGE if self._closed else None
        except EXPECTED_ERRORS as exc:
            # The run's last log line shows the reason; the traceback is detail.
            logger.debug("%s failed", sentence_case(self.name), exc_info=exc)
            status, error = LifecycleStatus.FAILED, failure_reason(exc)
        except Exception:
            # Its message may say anything, so only the log has it.
            logger.exception("%s failed unexpectedly", sentence_case(self.name))
            status, error = LifecycleStatus.FAILED, UNEXPECTED_FAILURE
        try:
            # A stop that comes now is too late to change how the run ended.
            with suppress(asyncio.CancelledError):
                await finish(
                    job.publish(
                        status,
                        log=None
                        if error is None
                        else log_entry(
                            JobOutcome.ERROR
                            if status is LifecycleStatus.FAILED
                            else JobOutcome.SKIPPED,
                            sentence_case(self.name),
                            error,
                        ),
                        error=error,
                    )
                )
        except Exception:
            logger.exception("Could not publish the %s %s event", self.name, status)
            self.latest = None
        return self.latest

    def remember(self, event: JobEvent) -> None:
        """Keep a run's latest *event* for clients that connect later."""
        self.latest = event

    @property
    def final(self) -> JobEvent | None:
        """The latest run's terminal event, once it has ended."""
        latest = self.latest
        return latest if latest is not None and latest.status.terminal else None

    def final_for(self, run_id: str) -> JobEvent | None:
        """Return the terminal event of the run *run_id*, if it is the one shown."""
        final = self.final
        return final if final is not None and final.run_id == run_id else None

    async def clear(self, run_id: str) -> bool:
        """Retire a run's result, stored and in memory, and tell the clients.

        Returns whether it was the one shown.
        """
        final = self.final_for(run_id)
        if final is None:
            return False
        async with self._database.write_session() as session:
            await session.exec(
                update(JobRun).where(col(JobRun.id) == run_id).values(cleared=True)
            )
        if self.latest is not final:
            return False
        self.latest = None
        self._publisher.publish("job.snapshot.cleared", {"kind": self.kind})
        return True
