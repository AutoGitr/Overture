"""One background job slot: its task, stop request and snapshots."""

lazy import asyncio
lazy import logging
lazy from collections.abc import Callable, Coroutine
lazy from dataclasses import dataclass
lazy from datetime import datetime
lazy from functools import partial
lazy from typing import Any

lazy from overture.db.models.job_result import JobRun
lazy from overture.db.session import Database
lazy from overture.domain import JobKind, LifecycleStatus, SnapshotClearStatus
lazy from overture.jobs.results import STREAMED_KEYS
lazy from overture.jobs.runner import JobBody, JobContext, JobPersistence
lazy from overture.schemas.common import JobEnvelope
lazy from overture.utils.errors import ConflictError
lazy from overture.utils.text import sentence_case
lazy from overture.utils.waiting import background_context
lazy from overture.ws.events import EventPublisher

logger = logging.getLogger(__name__)


@dataclass(slots=True, frozen=True)
class JobSnapshot:
    """An event a job published, kept for clients that connect later."""

    event: str
    payload: JobEnvelope

    @property
    def failed(self) -> bool:
        """Whether the event reports a failed run."""
        return self.payload.job.status is LifecycleStatus.FAILED


#: How long a stopped job may keep its slot before the task is cancelled.
#: Long enough that any runner reaches its next stop check first, so a
#: cooperative run is never cut short; short enough that one stuck in a call
#: that never returns still frees the slot while the user is watching.
STOP_GRACE_SECONDS = 60.0


class ManagedBackgroundJob:
    """One background slot: its task, its stop request, and its snapshots.

    The slot - not the job body - guarantees what clients depend on: exactly
    one terminal event per run, and a slot that always frees. A body that
    returns normally publishes its own terminal event through
    :func:`run_managed_job`; one that is cancelled, or that raises past that
    point, has its terminal event published here instead. Neither path can
    publish twice, because this one only fires when no terminal snapshot was
    recorded for the run.
    """

    def __init__(
        self, kind: JobKind, publisher: EventPublisher, *, database: Database
    ) -> None:
        self.kind = kind
        self.name = kind.label
        self.publisher = publisher
        self._database = database
        self.task: asyncio.Task[None] | None = None
        #: The latest run's terminal event, until it is cleared or a run starts.
        self.final_snapshot: JobSnapshot | None = None
        #: The running run's latest event, as progress.
        self.resume_snapshot: JobSnapshot | None = None
        self._stop_event = asyncio.Event()
        self._shutdown_event = asyncio.Event()
        self._teardown: set[asyncio.Task[None]] = set()
        self._stop_watchdog: asyncio.Task[None] | None = None
        self._idle = asyncio.Event()
        self._idle.set()
        self._closed = False

    @property
    def running(self) -> bool:
        """Whether a background task is active."""
        return not self._idle.is_set()

    async def wait_idle(self) -> None:
        """Wait until this slot has no running task.

        Callers that need the slot next - a scheduled run queued behind a
        manual one - await this instead of polling ``running`` on a timer.
        """
        await self._idle.wait()

    async def shutdown(self) -> None:
        """Cancel the active run and finish all slot-owned teardown work."""
        self._closed = True
        task = self.task
        if task is not None and not task.done():
            self._shutdown_event.set()
            self._stop_event.set()
            task.cancel()
        if task is not None:
            # The task's own done callback, which publishes the fallback
            # terminal event, runs before this gather returns.
            await asyncio.gather(task, return_exceptions=True)
        # A finished teardown task leaves the set only once its callback has
        # run, so wait for the unfinished ones rather than for the set to empty.
        while pending := {task for task in self._teardown if not task.done()}:
            await asyncio.wait(pending)

    async def start_when_idle(self, body: JobBody) -> asyncio.Task[None]:
        """Wait for the slot, start the job in it, and return its task."""
        while (task := self.start_with_context(body)) is None:
            await self.wait_idle()
        return task

    async def run_when_idle(
        self,
        body: JobBody,
        *,
        on_start: Callable[[asyncio.Task[None]], None] | None = None,
    ) -> None:
        """Wait for the slot, run the job in it, and wait for that run to end.

        *on_start* sees the run's task as soon as it is created. Cancelling the
        caller leaves the run going; a run that fails or is stopped by
        cancellation raises :class:`RuntimeError` here instead of cancelling
        the caller.
        """
        task = await self.start_when_idle(body)
        if on_start is not None:
            on_start(task)
        await asyncio.wait([task])
        if task.cancelled():
            raise RuntimeError(f"{self.name} was cancelled")
        if (failure := task.exception()) is not None:
            raise RuntimeError(f"{self.name} failed") from failure

    def start_with_context(self, body: JobBody) -> asyncio.Task[None] | None:
        """Start the job and return its task, or ``None`` while one is running."""
        if self._closed:
            raise ConflictError(f"{self.name} is stopping")
        if self.running:
            return None

        self._idle.clear()
        context = self.new_run()
        task = asyncio.create_task(body(context), context=background_context())
        self.task = task
        task.add_done_callback(partial(self._on_done, context))
        return task

    def new_run(self) -> JobContext:
        """Return the context of a run that starts now and replaces the last one."""
        self._stop_event = asyncio.Event()
        self._shutdown_event = asyncio.Event()
        self.final_snapshot = None
        self.resume_snapshot = None
        return JobContext(
            persistence=JobPersistence(self._database, self.kind),
            publisher=self.publisher,
            remember=self.remember,
            stop_event=self._stop_event,
            shutdown_event=self._shutdown_event,
        )

    def request_stop(self) -> bool:
        """Ask the running job to stop, and return whether one was running.

        The flag is cooperative, so a body parked in a long call would hold
        the slot indefinitely. A watchdog cancels the task once the grace
        period is up, and :meth:`_on_done` publishes the terminal event either
        way, so the view leaves "running" whether the body cooperated or not.
        """
        if not self.running:
            return False
        self._stop_event.set()
        task = self.task
        if task is not None and self._stop_watchdog is None:
            self._stop_watchdog = self._spawn(self._cancel_unstopped(task))
        return True

    async def _cancel_unstopped(self, task: asyncio.Task[None]) -> None:
        """Cancel a task that did not act on its stop request in time."""
        await asyncio.wait([task], timeout=STOP_GRACE_SECONDS)
        if task.done():
            return
        logger.warning(
            "%s did not stop within %.0fs; cancelling it",
            sentence_case(self.name),
            STOP_GRACE_SECONDS,
        )
        task.cancel()

    def remember(self, event: str, payload: JobEnvelope) -> None:
        """Keep a run's latest event, so a page loaded now shows where it stands.

        A run under way is resumed from its figures, whichever event had them,
        so its first event is kept as progress too.
        """
        if payload.job.status.terminal:
            self.final_snapshot = JobSnapshot(event, payload)
            self.resume_snapshot = None
            return
        progress = LifecycleStatus.PROGRESS
        self.resume_snapshot = JobSnapshot(
            f"{self.kind.event_prefix}.{progress}",
            payload.model_copy(
                update={"job": payload.job.model_copy(update={"status": progress})}
            ),
        )

    def final_for(self, expected_finished_at: datetime) -> JobSnapshot | None:
        """Return the terminal snapshot a client token names, if it is current."""
        final = self.final_snapshot
        if final is None or final.payload.finished_at != expected_finished_at:
            return None
        return final

    def clear_final_snapshot(
        self,
        expected_finished_at: datetime,
    ) -> SnapshotClearStatus:
        """Clear a matching terminal snapshot without discarding a newer result."""
        if self.final_snapshot is None:
            return "empty"
        if self.final_for(expected_finished_at) is None:
            return "stale"
        self.final_snapshot = None
        return "cleared"

    async def clear_result(self, expected_finished_at: datetime) -> SnapshotClearStatus:
        """Retire the named result, stored and in memory, and tell the clients."""
        if (final := self.final_for(expected_finished_at)) is not None:
            async with self._database.write_session() as session:
                run = await session.get(JobRun, final.payload.run_id)
                if run is not None:
                    run.cleared = True
                    session.add(run)
        status: SnapshotClearStatus = "empty"

        def clear_and_build_event() -> tuple[str, object] | None:
            nonlocal status
            status = self.clear_final_snapshot(expected_finished_at)
            if status != "cleared":
                return None
            return "job.snapshot.cleared", {
                "kind": self.kind,
                "finished_at": expected_finished_at,
            }

        await self.publisher.broadcast_built(clear_and_build_event)
        return status

    async def retire_result(self, snapshot: JobSnapshot | None) -> None:
        """Retire the finished run *snapshot* describes, if it is still the result.

        A scheduled run's result goes once its schedule has summarised it,
        whatever its outcome; only runs started by hand keep their results
        until cleared or replaced by the next run.
        """
        if snapshot is not None and snapshot.payload.finished_at is not None:
            await self.clear_result(snapshot.payload.finished_at)

    def _on_done(self, context: JobContext, task: asyncio.Task[None]) -> None:
        """Observe completion while retaining the slot through finalization."""
        self._spawn(self._finalize(context, task))

    async def _finalize(self, context: JobContext, task: asyncio.Task[None]) -> None:
        failure = None if task.cancelled() else task.exception()
        try:
            if self.final_snapshot is None:
                await self._publish_unfinished(
                    context, failure, cancelled=task.cancelled()
                )
            elif failure is not None:
                logger.error(
                    "%s failed after publishing its result",
                    sentence_case(self.name),
                    exc_info=failure,
                )
        finally:
            self.task = None
            if self._stop_watchdog is not None:
                self._stop_watchdog.cancel()
            self._stop_watchdog = None
            self._idle.set()

    async def _publish_unfinished(
        self, context: JobContext, failure: BaseException | None, *, cancelled: bool
    ) -> None:
        """Publish the terminal event for a run whose body never sent one.

        A body that completes without a terminal event of its own reports its
        result itself (an incremental sync poll does), so only a run that was
        stopped or failed is written to the container log here.
        """
        if failure is not None:
            status, error = LifecycleStatus.FAILED, "Background operation failed"
        elif cancelled:
            status, error = LifecycleStatus.STOPPED, None
        else:
            status, error = LifecycleStatus.COMPLETED, None
        latest = self.resume_snapshot
        try:
            await context.publish_lifecycle(
                status,
                {}
                if latest is None
                else latest.payload.model_dump(exclude=STREAMED_KEYS),
                error=error,
                exc=failure,
                quiet=status is LifecycleStatus.COMPLETED,
            )
        except Exception:
            logger.exception("Could not publish the %s %s event", self.name, status)

    def _spawn(self, coro: Coroutine[Any, Any, None]) -> asyncio.Task[None]:
        """Run one teardown coroutine, holding a reference until it finishes."""
        task = asyncio.create_task(coro)
        self._teardown.add(task)
        task.add_done_callback(self._teardown.discard)
        return task
