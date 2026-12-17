"""Running one managed job body: its context, progress and terminal event."""

lazy import asyncio
lazy import logging
lazy import time
lazy from collections.abc import AsyncGenerator, Callable, Coroutine, Mapping
lazy from contextlib import asynccontextmanager
lazy from dataclasses import dataclass, field, replace
lazy from datetime import datetime
lazy from functools import partial
lazy from typing import Any
lazy from uuid import uuid4

lazy from overture.db.session import CHUNK_SIZE, Database
lazy from overture.domain import JobOutcome, LifecycleStatus
lazy from overture.jobs import results as job_results
lazy from overture.jobs.lifecycle import (
    INTERRUPTED_MESSAGE,
    ManagedJobLifecycle,
    log_job_event,
    publish_job_lifecycle,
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
lazy from overture.ws.events import EventPublisher

#: What a run streams to its own tables rather than keeping in its payload.
JOB_STREAMED_KEYS = frozenset({"issues", "results"})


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

    def __init__(
        self, database: Database, lifecycle: ManagedJobLifecycle, started_at: datetime
    ) -> None:
        self.database = database
        self.lifecycle = lifecycle
        self.started_at = started_at
        self.run_id = uuid4().hex
        self._log = job_results.UnwrittenLog(self.run_id)
        self._summarised_at: float | None = None

    def add_log(self, entry: JobLogEntry) -> None:
        """Keep one log line for the next write; the log can be read meanwhile."""
        self._log.lines.append(entry)

    async def record(
        self,
        event: str,
        published: JobEnvelope,
        results: list[StrictBaseModel],
        *,
        is_progress: bool,
    ) -> None:
        """Write the run's state after *event*, with its new *results* and log lines.

        A progress event without results is written only once enough lines wait
        or enough time has passed since the last write.
        """
        now = time.monotonic()
        if (
            is_progress
            and not results
            and len(self._log.lines) < CHUNK_SIZE
            and self._summarised_at is not None
            and now - self._summarised_at < _PROGRESS_SUMMARY_INTERVAL
        ):
            return
        batch = list(self._log.lines)
        await job_results.persist(
            self.database,
            run_id=self.run_id,
            kind=self.lifecycle.kind,
            started_at=self.started_at,
            event=event,
            # Stored as its event schema serialises it, as the browser receives it.
            summary=published.model_dump(mode="json", exclude=set(JOB_STREAMED_KEYS)),
            results=results,
            log=batch,
        )
        self._log.wrote(len(batch))
        self._summarised_at = now


@dataclass(slots=True, frozen=True)
class JobContext:
    """Runtime helpers passed into a managed background job."""

    lifecycle: ManagedJobLifecycle
    started_at: datetime
    save_snapshot: Callable[[str, JobEnvelope], None]
    save_resume_snapshot: Callable[[str, JobEnvelope], None]
    publisher: EventPublisher
    #: Set once the run is asked to stop.
    stop_event: asyncio.Event = field(default_factory=asyncio.Event)
    persistence: JobPersistence | None = None
    #: What the run's log adds up to; every event carries it.
    counts: OutcomeCounts = field(default_factory=OutcomeCounts)
    shutdown_event: asyncio.Event = field(default_factory=asyncio.Event)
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
        snapshot: bool = False,
        exc: BaseException | None = None,
        result_batch: list[StrictBaseModel] | None = None,
        quiet: bool = False,
    ) -> None:
        """Publish a standard job lifecycle event carrying *fields*."""
        payload = dict(fields)
        # Matching and download settlement share one numbered, buffered log.
        async with self.publication_lock:
            payload.setdefault("started_at", self.started_at)
            if self.schedule is not None:
                payload.setdefault("schedule", self.schedule)
            name = self.lifecycle.kind.label
            if status is LifecycleStatus.STOPPED and self.shutdown_event.is_set():
                payload["error"] = payload.get("error") or INTERRUPTED_MESSAGE
                payload.setdefault(
                    "log", log_entry(JobOutcome.SKIPPED, name, INTERRUPTED_MESSAGE)
                )
            if (
                status is LifecycleStatus.FAILED
                and not quiet
                and isinstance(error := payload.get("error"), str)
                and error
            ):
                # The error ends the run's log as well as its terminal event.
                payload.setdefault(
                    "log", log_entry(JobOutcome.ERROR, sentence_case(name), error)
                )
            if (raw := payload.get("log")) is not None:
                entry = JobLogEntry.model_validate(raw)
                self.counts.add(entry)
                if self.persistence is not None:
                    self.persistence.add_log(entry)
            if self.persistence is not None:
                payload["run_id"] = self.persistence.run_id
            payload.update(self.counts.payload())
            event = await publish_job_lifecycle(
                self.lifecycle.kind,
                status,
                JobEnvelope,
                event_job_id=self.lifecycle.event_job_id,
                target=self.lifecycle.target,
                save_snapshot=self.save_snapshot if snapshot else None,
                save_resume_snapshot=self.save_resume_snapshot,
                publisher=self.publisher,
                persist=partial(
                    self.persistence.record,
                    results=result_batch or [],
                    is_progress=status is LifecycleStatus.PROGRESS,
                )
                if self.persistence is not None
                else None,
                payload=payload,
            )
            if not quiet:
                log_job_event(name, status, event, exc=exc)


class ManagedJob[TallyT: JobTally]:
    """Publishing surface handed to a managed job body.

    Owns the tally and the event names, so a runner emits progress with the
    fields it actually adds. Generic over the tally so a runner body reads and
    writes its own counters by name.
    """

    def __init__(
        self,
        context: JobContext,
        tally: TallyT,
        *,
        terminal_extras: Callable[[TallyT], Mapping[str, object]] | None = None,
    ) -> None:
        """Bind one tally to one lifecycle event prefix."""
        self.context = context
        self.tally = tally
        self._terminal_extras = terminal_extras

    async def _publish(
        self,
        status: LifecycleStatus,
        payload: dict[str, object],
        *,
        snapshot: bool = False,
        exc: BaseException | None = None,
    ) -> None:
        persistence = self.context.persistence
        if persistence is not None and self.tally.collect_key is not None:
            payload["results_total"] = self.tally.result_count
        batch = self.tally.drain_results() if persistence is not None else []
        try:
            await self.context.publish_lifecycle(
                status, payload, snapshot=snapshot, exc=exc, result_batch=batch
            )
        except BaseException:
            self.tally.restore_results(batch)
            raise

    def stop_requested(self) -> bool:
        """Return whether cancellation has been requested."""
        return self.context.stop_requested()

    async def started(self, **payload: object) -> None:
        """Publish the ``started`` lifecycle event."""
        await self._publish(LifecycleStatus.STARTED, payload)

    async def read(self, count: int) -> None:
        """Count *count* more targets read while planning, and publish the count."""
        if self.tally.total is not None:
            raise RuntimeError("A run reads its targets before it plans them")
        self.tally.read += count
        await self.progress()

    async def planned(self, total: int, **payload: object) -> None:
        """Fix the run's total from its complete work list, and publish it.

        Every target the run will report on - visited, or decided while
        planning - is counted here, so the total is right from this event on.
        """
        if self.tally.total is not None:
            raise RuntimeError("A run's total is planned once")
        self.tally.total = total
        await self.progress(**payload)

    async def report(
        self,
        outcome: JobOutcome,
        target: str,
        reason: str,
        *,
        count: int = 1,
        finished: bool = True,
        server: LogServer | None = None,
        **payload: object,
    ) -> None:
        """Write one outcome for *count* targets to the log, which counts it.

        *finished* says the line is the target's final word in this run, so it
        also advances ``done``; a download's later outcome passes ``False``.
        *server* is the media server the line is about, if it is about one.
        """
        if finished:
            self.tally.done += count
        await self.progress(
            log=log_entry(outcome, target, reason, server=server, count=count),
            **payload,
        )

    async def progress(self, **payload: object) -> None:
        """Publish a ``progress`` event carrying the current counters."""
        await self._publish(LifecycleStatus.PROGRESS, self.tally.as_payload(payload))

    async def publish_terminal(
        self,
        status: LifecycleStatus,
        *,
        exc: BaseException | None = None,
        **payload: object,
    ) -> None:
        """Publish a terminal event with counters, results, and a timestamp.

        *exc* is the failure a ``failed`` run logs with its traceback.
        """
        fields: dict[str, object] = {"finished_at": utc_now()}
        if self._terminal_extras:
            fields.update(self._terminal_extras(self.tally))
        fields = self.tally.as_payload(
            {**fields, **payload},
            include_collected=self.context.persistence is None,
        )
        await self._publish(status, fields, snapshot=True, exc=exc)


#: The body of one run of a managed job.
type JobBody = Callable[[JobContext], Coroutine[Any, Any, None]]


def scheduled(body: JobBody, schedule: str) -> JobBody:
    """Return *body* as a run that the saved schedule *schedule* started."""
    return lambda context: body(replace(context, schedule=schedule))


@asynccontextmanager
async def run_managed_job[TallyT: JobTally](
    context: JobContext,
    tally: TallyT,
    *,
    terminal_extras: Callable[[TallyT], Mapping[str, object]] | None = None,
    database: Database | None = None,
) -> AsyncGenerator[ManagedJob[TallyT]]:
    """Run a background job body and publish its terminal event exactly once.

    The body reports progress; this context owns the single terminal event
    for completion, cancellation, or failure.
    """
    if database is not None and context.persistence is None:
        context = replace(
            context,
            persistence=JobPersistence(database, context.lifecycle, context.started_at),
        )
    job = ManagedJob(
        context,
        tally,
        terminal_extras=terminal_extras,
    )
    try:
        yield job
    except asyncio.CancelledError:
        await job.publish_terminal(LifecycleStatus.STOPPED)
        raise
    except EXPECTED_ERRORS as exc:
        await job.publish_terminal(
            LifecycleStatus.FAILED, exc=exc, error=failure_reason(exc)
        )
    except Exception:
        # Its message may say anything, so only the log has it.
        logger.exception(
            "%s failed unexpectedly", sentence_case(context.lifecycle.kind.label)
        )
        await job.publish_terminal(LifecycleStatus.FAILED, error=UNEXPECTED_FAILURE)
    else:
        await job.publish_terminal(
            LifecycleStatus.STOPPED
            if job.stop_requested()
            else LifecycleStatus.COMPLETED,
        )
