"""One run of a job: what it counts, finds and logs, and the events that say so."""

lazy import asyncio
lazy import time
lazy from collections.abc import Callable, Coroutine
lazy from typing import Any
lazy from uuid import uuid4

lazy from overture.db.session import CHUNK_SIZE, Database
lazy from overture.domain import JobKind, JobOutcome, LifecycleStatus
lazy from overture.jobs import results as job_results
lazy from overture.jobs.lifecycle import log_job_event
lazy from overture.jobs.progress_log import OutcomeCounts, log_entry
lazy from overture.schemas.base import StrictBaseModel
lazy from overture.schemas.job_log import JobLogEntry, LogServer
lazy from overture.schemas.jobs import JobEvent
lazy from overture.utils.threads import finish
lazy from overture.utils.time import utc_now
lazy from overture.ws.events import EventPublisher

#: Seconds between the writes of a run's progress. Its counters, log lines and
#: findings wait for the first event after this, as a write per visited target
#: would cost more than the visit itself.
_WRITE_INTERVAL = 1.0


class ManagedJob:
    """One run of a job, as the body that does its work sees it.

    ``total`` is ``None`` while the run plans its work, and is set once, by
    :meth:`planned`, from the complete work list, so ``done`` only ever climbs
    towards a fixed number. Outcomes are not counted here: the log entries are
    the only source of them.
    """

    def __init__(
        self,
        kind: JobKind,
        publisher: EventPublisher,
        *,
        database: Database,
        remember: Callable[[JobEvent], None],
        schedule: str | None = None,
    ) -> None:
        """Begin a run, which the saved *schedule* started if it is named.

        *remember* keeps the run's latest event for clients that connect later.
        """
        self.kind = kind
        self.publisher = publisher
        self.run_id = uuid4().hex
        self.schedule = schedule
        self.done = 0
        self.total: int | None = None
        #: Queued downloads that have ended, saved or failed.
        self.settled = 0
        self._read = 0
        self._started_at = utc_now()
        self._database = database
        self._remember = remember
        self._counts = OutcomeCounts()
        #: Findings and log lines not yet written.
        self._findings: list[StrictBaseModel] = []
        self._lines: list[JobLogEntry] = []
        #: How many of the run's findings are written, and how many its events
        #: have carried.
        self._written = 0
        self._announced = 0
        self._latest: JobEvent | None = None
        self._written_at = time.monotonic()
        # Matching and download settlement share one numbered, buffered log.
        self._publishing = asyncio.Lock()

    def collect(self, *findings: StrictBaseModel) -> None:
        """Add findings, which the run's next event carries."""
        self._findings.extend(findings)

    async def publish(
        self,
        status: LifecycleStatus,
        *,
        log: JobLogEntry | None = None,
        error: str | None = None,
    ) -> JobEvent:
        """Publish an event with the current counters and the new findings.

        *error* is why the run failed.
        """
        async with self._publishing:
            if log is not None:
                self._counts.add(log)
                self._lines.append(log)
            found = self._written + len(self._findings)
            announced = max(0, self._announced - self._written)
            event = JobEvent.model_validate(
                {
                    "kind": self.kind,
                    "status": status,
                    "error": error,
                    "run_id": self.run_id,
                    "started_at": self._started_at,
                    "finished_at": utc_now() if status.terminal else None,
                    "schedule": self.schedule,
                    "done": self.done,
                    "total": self.total,
                    "read": self._read,
                    "settled": self.settled,
                    "results_total": found,
                    "log": log,
                    "results": self._findings[announced:],
                    **self._counts.payload(),
                }
            )
            if (
                status is not LifecycleStatus.PROGRESS
                or max(len(self._lines), len(self._findings)) >= CHUNK_SIZE
                or time.monotonic() - self._written_at >= _WRITE_INTERVAL
            ):
                await finish(self._write(event))
            self._latest = event
            self._remember(event)
            self.publisher.publish("job", event)
            self._announced = found
            log_job_event(event)
            return event

    async def flush(self) -> None:
        """Write the findings and log lines that wait, so all announced can be read."""
        async with self._publishing:
            if (self._findings or self._lines) and self._latest is not None:
                await finish(self._write(self._latest))

    async def _write(self, event: JobEvent) -> None:
        """Store the run as *event* leaves it, with the findings and lines that wait."""
        findings, lines = list(self._findings), list(self._lines)
        await job_results.persist(self._database, event, results=findings, log=lines)
        del self._lines[: len(lines)]
        del self._findings[: len(findings)]
        self._written += len(findings)
        self._written_at = time.monotonic()

    async def read(self, count: int) -> None:
        """Count *count* more targets read while planning, and publish the count."""
        if self.total is not None:
            raise RuntimeError("A run reads its targets before it plans them")
        self._read += count
        await self.progress()

    async def planned(self, total: int) -> None:
        """Fix the run's total from its complete work list, and publish it.

        Every target the run will report on - visited, or decided while
        planning - is counted here, so the total is right from this event on.
        """
        if self.total is not None:
            raise RuntimeError("A run's total is planned once")
        self.total = total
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
            self.done += count
        await self.publish(
            LifecycleStatus.PROGRESS,
            log=log_entry(outcome, target, reason, server=server, count=count),
        )

    async def progress(self) -> None:
        """Publish a ``progress`` event carrying the current counters."""
        await self.publish(LifecycleStatus.PROGRESS)


#: The work of one run of a job.
type JobBody = Callable[[ManagedJob], Coroutine[Any, Any, object]]
