"""One background job slot: its task, stop request and snapshots."""

lazy import asyncio
lazy import copy
lazy import logging
lazy from collections.abc import Callable, Coroutine
lazy from dataclasses import dataclass
lazy from typing import Any, cast

lazy from sqlmodel import col, select

lazy from .. import protocols
lazy from ..db.models.job_result import JobRun
lazy from ..db.session import Database
lazy from ..utils.time import utc_now_iso
lazy from .kinds import JOB_INTERNAL_KEYS, LifecycleStatus, SnapshotClearStatus
lazy from .lifecycle import ManagedJobLifecycle, label
lazy from .runner import JobContext, JobPersistence

logger = logging.getLogger(__name__)


@dataclass(slots=True, frozen=True)
class JobSnapshot:
    """An event a job published, kept for clients that connect later."""

    event: str
    payload: dict[str, Any]

    @property
    def failed(self) -> bool:
        """Whether the event reports a failed run."""
        return self.event.endswith(".failed")

    def _text(self, key: str) -> str | None:
        value = self.payload.get(key)
        return value if isinstance(value, str) and value else None

    @property
    def started_at(self) -> str | None:
        """When the run started, as ISO 8601."""
        return self._text("started_at")

    @property
    def finished_at(self) -> str | None:
        """When the run ended, as ISO 8601; it also names the result to clients."""
        return self._text("finished_at")

    @property
    def run_id(self) -> str | None:
        """The persisted run holding the log and findings, if the run kept one."""
        return self._text("run_id")

    @property
    def log_targets(self) -> dict[str, int]:
        """How many targets the run's log counts under each outcome."""
        return cast("dict[str, int]", self.payload.get("log_targets") or {})


#: How long a stopped job may keep its slot before the task is cancelled.
#: Long enough that any runner reaches its next stop check first, so a
#: cooperative run is never cut short; short enough that one stuck in a call
#: that never returns still frees the slot while the user is watching.
STOP_GRACE_SECONDS = 60.0


def _summary_payload(snapshot: JobSnapshot | None) -> dict[str, Any]:
    """Keep counters and result references without replaying a streamed batch."""
    if snapshot is None:
        return {}
    return {
        key: value
        for key, value in snapshot.payload.items()
        if key not in JOB_INTERNAL_KEYS
    }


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
        self,
        lifecycle: ManagedJobLifecycle,
        publisher: protocols.EventPublisher,
        *,
        database: Database | None = None,
    ) -> None:
        """Bind one job slot to the lifecycle events its runs publish."""
        self.lifecycle = lifecycle
        self.name = lifecycle.kind.label
        self.publisher = publisher
        self._database = database
        self._context: JobContext | None = None
        self.task: asyncio.Task[None] | None = None
        #: The latest run's terminal event, until it is cleared or a run starts.
        self.final_snapshot: JobSnapshot | None = None
        #: The running run's latest progress event.
        self.resume_snapshot: JobSnapshot | None = None
        self.started_at: str | None = None
        self._stop_event = asyncio.Event()
        self._teardown: set[asyncio.Task[None]] = set()
        self._stop_watchdog: asyncio.Task[None] | None = None
        self._idle = asyncio.Event()
        self._idle.set()
        self._closed = False

    @property
    def stop_requested(self) -> bool:
        """Return whether the current run has been asked to stop."""
        return self._stop_event.is_set()

    @property
    def running(self) -> bool:
        """Return whether a background task is active."""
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
            if self._context is not None:
                self._context.shutdown_event.set()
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

    async def start_when_idle(
        self,
        job_factory: Callable[[JobContext], Coroutine[Any, Any, None]],
    ) -> asyncio.Task[None]:
        """Wait for the slot, start the job in it, and return its task."""
        while not self.start_with_context(job_factory):
            await self.wait_idle()
        if self.task is None:
            raise RuntimeError(f"{self.name} has no task after starting")
        return self.task

    async def run_when_idle(
        self,
        job_factory: Callable[[JobContext], Coroutine[Any, Any, None]],
        *,
        on_start: Callable[[asyncio.Task[None]], None] | None = None,
    ) -> None:
        """Wait for the slot, run the job in it, and wait for that run to end.

        *on_start* sees the run's task as soon as it is created. Cancelling the
        caller leaves the run going; a run that fails or is stopped by
        cancellation raises :class:`RuntimeError` here instead of cancelling
        the caller.
        """
        task = await self.start_when_idle(job_factory)
        if on_start is not None:
            on_start(task)
        await asyncio.wait([task])
        if task.cancelled():
            raise RuntimeError(f"{self.name} was cancelled")
        if (failure := task.exception()) is not None:
            raise RuntimeError(f"{self.name} failed") from failure

    def start_with_context(
        self,
        job_factory: Callable[[JobContext], Coroutine[Any, Any, None]],
    ) -> bool:
        """Start the job if no task is already running."""
        if self._closed:
            raise RuntimeError(f"{self.name} is stopping")
        if self.running:
            return False

        self._stop_event = asyncio.Event()
        self.final_snapshot = None
        self.resume_snapshot = None
        self._idle.clear()
        self.started_at = utc_now_iso()
        context = JobContext(
            lifecycle=self.lifecycle,
            started_at=self.started_at,
            stop_event=self._stop_event,
            save_snapshot=self.save_snapshot,
            save_resume_snapshot=self.save_resume_snapshot,
            publisher=self.publisher,
            persistence=JobPersistence(self._database, self.lifecycle, self.started_at)
            if self._database is not None
            else None,
        )
        self._context = context
        task = asyncio.create_task(job_factory(context))
        self.task = task
        task.add_done_callback(self._on_done)
        return True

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
            label(self.name),
            STOP_GRACE_SECONDS,
        )
        task.cancel()

    def save_snapshot(self, event: str, payload: dict[str, Any]) -> None:
        """Remember the latest final payload so clients can restore after reload."""
        self.final_snapshot = JobSnapshot(event, payload)
        self.resume_snapshot = None

    def save_resume_snapshot(self, event: str, payload: dict[str, Any]) -> None:
        """Remember the latest running payload so clients can resume after reload."""
        self.resume_snapshot = JobSnapshot(event, payload)

    def final_for(self, expected_finished_at: str) -> JobSnapshot | None:
        """Return the terminal snapshot a client token names, if it is current."""
        final = self.final_snapshot
        if final is None or final.finished_at != expected_finished_at:
            return None
        return final

    def has_final_snapshot(self, expected_finished_at: str) -> bool:
        """Return whether the current terminal snapshot matches a client token."""
        return self.final_for(expected_finished_at) is not None

    def clear_final_snapshot(
        self,
        expected_finished_at: str,
    ) -> SnapshotClearStatus:
        """Clear a matching terminal snapshot without discarding a newer result."""
        if self.final_snapshot is None:
            return "empty"
        if not self.has_final_snapshot(expected_finished_at):
            return "stale"
        self.final_snapshot = None
        return "cleared"

    async def clear_result(self, expected_finished_at: str) -> SnapshotClearStatus:
        """Retire the named result, stored and in memory, and tell the clients."""
        final = self.final_for(expected_finished_at)
        if final is not None and self._database is not None:
            async with self._database.write_session() as session:
                if final.run_id is not None:
                    run = await session.get(JobRun, final.run_id)
                else:
                    run = (
                        await session.exec(
                            select(JobRun).where(
                                JobRun.kind == self.lifecycle.kind,
                                col(JobRun.summary)["finished_at"].as_string()
                                == expected_finished_at,
                            )
                        )
                    ).one_or_none()
                if run is not None:
                    run.cleared = True
                    session.add(run)
        status: SnapshotClearStatus = "empty"

        def clear_and_build_event() -> tuple[str, Any] | None:
            nonlocal status
            status = self.clear_final_snapshot(expected_finished_at)
            if status != "cleared":
                return None
            return "job.snapshot.cleared", {
                "kind": self.lifecycle.kind,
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
        if snapshot is not None and snapshot.finished_at is not None:
            await self.clear_result(snapshot.finished_at)

    def patch_final_snapshot(
        self,
        expected_finished_at: str,
        patcher: Callable[[dict[str, Any]], dict[str, Any]],
    ) -> tuple[str, dict[str, Any]] | None:
        """Patch a matching terminal snapshot and return its event and payload."""
        final = self.final_for(expected_finished_at)
        if final is None:
            return None
        payload = patcher(copy.deepcopy(final.payload))
        self.save_snapshot(final.event, payload)
        return final.event, payload

    def _on_done(self, task: asyncio.Task[None]) -> None:
        """Observe completion while retaining the slot through finalization."""
        failure = None if task.cancelled() else task.exception()
        if self.task is task:
            self._spawn(self._finalize(task, self.started_at, failure))

    async def _finalize(
        self,
        task: asyncio.Task[None],
        started_at: str | None,
        failure: BaseException | None,
    ) -> None:
        try:
            if self.task is not task or self.started_at != started_at:
                return
            if self.final_snapshot is None:
                status = (
                    LifecycleStatus.STOPPED
                    if task.cancelled()
                    else LifecycleStatus.FAILED
                    if failure
                    else LifecycleStatus.COMPLETED
                )
                await self._publish_unfinished(
                    status,
                    error="Background operation failed" if failure else None,
                    exc=failure,
                )
            elif failure is not None:
                logger.error(
                    "%s failed after publishing its result",
                    label(self.name),
                    exc_info=failure,
                )
        finally:
            if self.task is task:
                self.task = None
                if self._stop_watchdog is not None:
                    self._stop_watchdog.cancel()
                self._stop_watchdog = None
                self._idle.set()

    async def _publish_unfinished(
        self,
        status: LifecycleStatus,
        *,
        error: str | None = None,
        exc: BaseException | None = None,
    ) -> None:
        """Publish the terminal event for a run whose body never sent one.

        A body that completes without a terminal event of its own reports its
        result itself (an incremental sync poll does), so only a run that was
        stopped or failed is written to the container log here.
        """
        try:
            if self._context is None:
                return
            await self._context.publish_lifecycle(
                status,
                quiet=status is LifecycleStatus.COMPLETED,
                exc=exc,
                error=error,
                finished_at=utc_now_iso(),
                snapshot=True,
                **_summary_payload(self.resume_snapshot),
            )
        except Exception:
            logger.exception("Could not publish the %s %s event", self.name, status)

    def _spawn(self, coro: Coroutine[Any, Any, None]) -> asyncio.Task[None] | None:
        """Run one teardown coroutine, holding a reference until it finishes."""
        try:
            task = asyncio.create_task(coro)
        except RuntimeError:
            coro.close()
            logger.debug(
                "Could not run %s teardown; the event loop is closed", self.name
            )
            return None
        self._teardown.add(task)
        task.add_done_callback(self._teardown_done)
        return task

    def _teardown_done(self, task: asyncio.Task[None]) -> None:
        self._teardown.discard(task)
        if not task.cancelled() and (failure := task.exception()) is not None:
            logger.error("Finishing the %s run failed", self.name, exc_info=failure)
