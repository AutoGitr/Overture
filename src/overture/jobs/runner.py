"""Running one managed job body: its context, progress and terminal event."""

lazy import asyncio
lazy import logging
lazy import time
lazy from collections.abc import AsyncGenerator, Callable, Coroutine, Mapping, Sequence
lazy from contextlib import asynccontextmanager
lazy from dataclasses import dataclass, field, replace
lazy from functools import partial
lazy from typing import Any
lazy from uuid import uuid4

lazy from overture.db.session import CHUNK_SIZE, Database
lazy from overture.domain import JobKind, JobOutcome, LifecycleStatus
lazy from overture.jobs import results as job_results
lazy from overture.jobs.lifecycle import (
    INTERRUPTED_MESSAGE,
    log_job_event,
    publish_job_event,
)
lazy from overture.jobs.progress_log import OutcomeCounts, log_entry
lazy from overture.jobs.tally import JobTally
lazy from overture.schemas.base import StrictBaseModel
lazy from overture.schemas.common import JobEnvelope
lazy from overture.schemas.job_log import JobLogEntry, LogServer
lazy from overture.utils.failures import (
    EXPECTED_ERRORS,
    UNEXPECTED_FAILURE,
    failure_reason,
)
lazy from overture.utils.text import sentence_case
lazy from overture.utils.time import utc_now
lazy from overture.ws.events import EventPublisher, event_model

logger = logging.getLogger(__name__)

#: Seconds between persisted summaries of progress that brings no new results.
#: Results are written as they arrive; the counters and log lines wait for the
#: first event after this, as a write per visited target would cost more than
#: the visit itself. The log reads its waiting lines meanwhile.
_PROGRESS_SUMMARY_INTERVAL = 1.0


class JobPersistence:
    """One run's durable summary, its progress log and its result batches.

    Log lines are written in batches with the summary rather than one
    transaction per line.
    """

    def __init__(self, database: Database, kind: JobKind) -> None:
        self.database = database
        self.kind = kind
        self.started_at = utc_now()
        self.run_id = uuid4().hex
        self._log = job_results.UnwrittenLog(self.run_id)
        self._summarised_at: float | None = None

    def add_log(self, entry: JobLogEntry) -> None:
        """Keep one log line for the next write; the log can be read meanwhile."""
        self._log.lines.append(entry)

    async def record(
        self, event: str, published: JobEnvelope, results: Sequence[StrictBaseModel]
    ) -> None:
        """Write the run's state after *event*, with its new *results* and log lines.

        A progress event without results is written only once enough lines wait
        or enough time has passed since the last write.
        """
        now = time.monotonic()
        if (
            published.job.status is LifecycleStatus.PROGRESS
            and not results
            and len(self._log.lines) < CHUNK_SIZE
            and self._summarised_at is not None
            and now - self._summarised_at < _PROGRESS_SUMMARY_INTERVAL
        ):
            return
        batch = list(self._log.lines)
        await job_results.persist(
            self.database, event, published, results=results, log=batch
        )
        self._log.wrote(len(batch))
        self._summarised_at = now


@dataclass(slots=True, frozen=True)
class JobContext:
    """Runtime helpers passed into a managed background job."""

    persistence: JobPersistence
    publisher: EventPublisher
    #: Keeps the run's latest event for clients that connect later.
    remember: Callable[[str, JobEnvelope], None]
    #: Set once the run is asked to stop.
    stop_event: asyncio.Event = field(default_factory=asyncio.Event)
    #: Set once the application is stopping the run.
    shutdown_event: asyncio.Event = field(default_factory=asyncio.Event)
    #: What the run's log adds up to; every event carries it.
    counts: OutcomeCounts = field(default_factory=OutcomeCounts)
    publication_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    #: The saved schedule that started the run, which its events name.
    schedule: str | None = None

    def stop_requested(self) -> bool:
        """Return whether the run has been asked to stop."""
        return self.stop_event.is_set()

    async def publish_lifecycle(
        self,
        status: LifecycleStatus,
        fields: Mapping[str, object] = frozendict(),
        *,
        log: JobLogEntry | None = None,
        error: str | None = None,
        exc: BaseException | None = None,
        results: Sequence[StrictBaseModel] = (),
        quiet: bool = False,
    ) -> None:
        """Publish a standard job lifecycle event carrying *fields*.

        *error* is why the run failed, and *exc* the failure its container log
        line gets the traceback of. A *quiet* event leaves that log alone.
        """
        kind = self.persistence.kind
        # Matching and download settlement share one numbered, buffered log.
        async with self.publication_lock:
            if status is LifecycleStatus.STOPPED and self.shutdown_event.is_set():
                error = INTERRUPTED_MESSAGE
                log = log_entry(JobOutcome.SKIPPED, kind.label, error)
            elif status is LifecycleStatus.FAILED and error is not None:
                # The error ends the run's log as well as its terminal event.
                log = log_entry(JobOutcome.ERROR, sentence_case(kind.label), error)
            if log is not None:
                self.counts.add(log)
                self.persistence.add_log(log)
            name = f"{kind.event_prefix}.{status}"
            event = event_model(
                name,
                {
                    **fields,
                    "job": {
                        "kind": kind,
                        "status": status,
                        "error": None if error is None else {"message": error},
                    },
                    "run_id": self.persistence.run_id,
                    "started_at": self.persistence.started_at,
                    "finished_at": utc_now() if status.terminal else None,
                    "schedule": self.schedule,
                    "log": log,
                    **self.counts.payload(),
                },
                JobEnvelope,
            )
            await self.persistence.record(name, event, results)
            await publish_job_event(
                self.publisher, name, event, partial(self.remember, name, event)
            )
            if not quiet:
                log_job_event(event, exc=exc)


class ManagedJob[TallyT: JobTally]:
    """Publishing surface handed to a managed job body.

    Owns the tally and the event names, so a runner emits progress with the
    fields it actually adds. Generic over the tally so a runner body reads and
    writes its own counters by name.
    """

    def __init__(self, context: JobContext, tally: TallyT) -> None:
        self.context = context
        self.tally = tally

    async def publish(
        self,
        status: LifecycleStatus,
        *,
        log: JobLogEntry | None = None,
        error: str | None = None,
        exc: BaseException | None = None,
    ) -> None:
        """Publish an event with the current counters and the new results."""
        fields: dict[str, object] = dict(self.tally.counters())
        if results := self.tally.drain_results():
            fields["results"] = results
        try:
            await self.context.publish_lifecycle(
                status, fields, log=log, error=error, exc=exc, results=results
            )
        except BaseException:
            self.tally.restore_results(results)
            raise

    def stop_requested(self) -> bool:
        """Return whether cancellation has been requested."""
        return self.context.stop_requested()

    async def started(self) -> None:
        """Publish the ``started`` lifecycle event."""
        await self.publish(LifecycleStatus.STARTED)

    async def read(self, count: int) -> None:
        """Count *count* more targets read while planning, and publish the count."""
        if self.tally.total is not None:
            raise RuntimeError("A run reads its targets before it plans them")
        self.tally.read += count
        await self.progress()

    async def planned(self, total: int) -> None:
        """Fix the run's total from its complete work list, and publish it.

        Every target the run will report on - visited, or decided while
        planning - is counted here, so the total is right from this event on.
        """
        if self.tally.total is not None:
            raise RuntimeError("A run's total is planned once")
        self.tally.total = total
        await self.progress()

    async def report(
        self,
        outcome: JobOutcome,
        target: str,
        reason: str,
        *,
        count: int = 1,
        finished: bool = True,
        server: LogServer | None = None,
    ) -> None:
        """Write one outcome for *count* targets to the log, which counts it.

        *finished* says the line is the target's final word in this run, so it
        also advances ``done``; a download's later outcome passes ``False``.
        *server* is the media server the line is about, if it is about one.
        """
        if finished:
            self.tally.done += count
        await self.publish(
            LifecycleStatus.PROGRESS,
            log=log_entry(outcome, target, reason, server=server, count=count),
        )

    async def progress(self) -> None:
        """Publish a ``progress`` event carrying the current counters."""
        await self.publish(LifecycleStatus.PROGRESS)


#: The body of one run of a managed job.
type JobBody = Callable[[JobContext], Coroutine[Any, Any, None]]


def scheduled(body: JobBody, schedule: str) -> JobBody:
    """Return *body* as a run that the saved schedule *schedule* started."""
    return lambda context: body(replace(context, schedule=schedule))


@asynccontextmanager
async def run_managed_job[TallyT: JobTally](
    context: JobContext, tally: TallyT
) -> AsyncGenerator[ManagedJob[TallyT]]:
    """Run a background job body and publish its terminal event exactly once.

    The body reports progress; this context owns the single terminal event
    for completion, cancellation, or failure.
    """
    job = ManagedJob(context, tally)
    try:
        yield job
    except asyncio.CancelledError:
        await job.publish(LifecycleStatus.STOPPED)
        raise
    except EXPECTED_ERRORS as exc:
        await job.publish(LifecycleStatus.FAILED, error=failure_reason(exc), exc=exc)
    except Exception:
        # Its message may say anything, so only the log has it.
        logger.exception(
            "%s failed unexpectedly", sentence_case(context.persistence.kind.label)
        )
        await job.publish(LifecycleStatus.FAILED, error=UNEXPECTED_FAILURE)
    else:
        await job.publish(
            LifecycleStatus.STOPPED
            if job.stop_requested()
            else LifecycleStatus.COMPLETED
        )
