"""The runs job slots keep: what clients read and clear, and late patches."""

lazy from collections.abc import Callable, Hashable, Iterable, Mapping
lazy from datetime import datetime
lazy from typing import Any

lazy from sqlmodel import col, select

lazy from overture.db.models.job_result import JobResult
lazy from overture.db.session import PAGE_SIZE, Database
lazy from overture.domain import JobKind, JobOutcome
lazy from overture.jobs import results as job_results
lazy from overture.jobs.slot import ManagedBackgroundJob
lazy from overture.schemas.job_snapshots import (
    JobLogPage,
    JobResults,
    JobSnapshotClearResponse,
)
lazy from overture.utils.errors import ConflictError
lazy from overture.ws.events import EventPublisher


async def require_findings(
    job: ManagedBackgroundJob,
    finished_at: datetime,
    requested: Iterable[Hashable],
    *,
    key: Callable[[dict[str, Any]], Hashable],
    database: Database,
    stale_message: str,
) -> None:
    """Require the run that ended at *finished_at* to be the result shown.

    Every *requested* key must name one of its findings.

    Raises:
        ConflictError: Saying *stale_message*, when one does not.
    """
    final = job.final_for(finished_at)
    if final is None:
        raise ConflictError(stale_message)
    stored = await job_results.results(database, final.payload.run_id)
    missing = set(requested).difference(key(row) for row in stored.items)
    if missing or job.final_for(finished_at) is None:
        raise ConflictError(stale_message)


async def patch_findings(
    job: ManagedBackgroundJob,
    finished_at: datetime,
    patch: Callable[[dict[str, Any]], None],
    *,
    database: Database,
    publisher: EventPublisher,
) -> None:
    """Change stored findings in bounded transactions, then notify clients.

    *patch* changes the finding it is given in place. Clients are told by the
    run's terminal event sent again, which has them read the findings anew.
    """
    final = job.final_for(finished_at)
    if final is None:
        return
    offset = 0
    while True:
        async with database.write_session() as session:
            rows = (
                await session.exec(
                    select(JobResult)
                    .where(
                        JobResult.run_id == final.payload.run_id,
                        JobResult.ordinal >= offset,
                    )
                    .order_by(col(JobResult.ordinal))
                    .limit(PAGE_SIZE)
                )
            ).all()
            for row in rows:
                patched = dict(row.payload)
                patch(patched)
                if patched != row.payload:
                    row.payload = patched
                    session.add(row)
        if len(rows) < PAGE_SIZE:
            break
        offset = rows[-1].ordinal + 1

    def current_result() -> tuple[str, object] | None:
        current = job.final_for(finished_at)
        return None if current is None else (current.event, current.payload)

    await publisher.broadcast_built(current_result)


class JobSnapshots:
    """What clients read and clear of the runs each job slot keeps."""

    def __init__(
        self, *, job_slots: Mapping[JobKind, ManagedBackgroundJob], database: Database
    ) -> None:
        self._slots = job_slots
        self._database = database

    async def clear(
        self, kind: JobKind, finished_at: datetime
    ) -> JobSnapshotClearResponse:
        """Clear one matching terminal result snapshot and notify active clients."""
        status = await self._slots[kind].clear_result(finished_at)
        return JobSnapshotClearResponse(
            status=status, kind=kind, finished_at=finished_at
        )

    async def results(self, run_id: str) -> JobResults:
        """Return every retained finding of a run, in the order found."""
        return await job_results.results(self._database, run_id)

    async def log_page(
        self,
        run_id: str,
        offset: int,
        limit: int,
        *,
        outcomes: frozenset[JobOutcome],
        hidden_servers: frozenset[int] = frozenset(),
    ) -> JobLogPage:
        """Return an ordered, bounded page of a retained run's progress log."""
        return await job_results.log_page(
            self._database,
            run_id,
            offset,
            limit,
            outcomes=outcomes,
            hidden_servers=hidden_servers,
        )
