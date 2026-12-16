"""The runs job slots keep: what clients read and clear, and late patches."""

lazy import copy
lazy from collections.abc import Callable, Hashable, Iterable, Mapping
lazy from datetime import datetime
lazy from typing import Any, cast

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


async def require_snapshot_keys(
    job: ManagedBackgroundJob,
    finished_at: datetime,
    *,
    collection: str,
    database: Database,
    requested: Iterable[Hashable],
    row_key: Callable[[dict[str, Any]], Hashable],
    stale_message: str,
) -> None:
    """Require every requested action to belong to the named result snapshot."""
    final = job.final_for(finished_at)
    if final is None:
        raise ConflictError(stale_message)
    missing = set(requested)
    if final.payload.run_id is not None:
        stored = await job_results.results(database, final.payload.run_id)
        missing.difference_update(row_key(row) for row in stored.items)
    else:
        rows = final.payload.model_dump(mode="json").get(collection)
        if isinstance(rows, list):
            missing.difference_update(
                row_key(cast("dict[str, Any]", row))
                for row in cast("list[object]", rows)
                if isinstance(row, dict)
            )
    if missing or not job.has_final_snapshot(finished_at):
        raise ConflictError(stale_message)


async def patch_snapshot(
    job: ManagedBackgroundJob,
    finished_at: datetime,
    *,
    collection: str,
    patcher: Callable[[dict[str, Any]], dict[str, Any]],
    database: Database,
    publisher: EventPublisher,
) -> None:
    """Patch findings in bounded transactions, then notify the current view."""
    final = job.final_for(finished_at)
    if final is None:
        return
    if (run_id := final.payload.run_id) is not None:
        offset = 0
        while True:
            async with database.write_session() as session:
                rows = (
                    await session.exec(
                        select(JobResult)
                        .where(JobResult.run_id == run_id, JobResult.ordinal >= offset)
                        .order_by(col(JobResult.ordinal))
                        .limit(PAGE_SIZE)
                    )
                ).all()
                for row in rows:
                    updated = patcher({collection: [copy.deepcopy(row.payload)]})[
                        collection
                    ][0]
                    if updated != row.payload:
                        row.payload = updated
                        session.add(row)
            if len(rows) < PAGE_SIZE:
                break
            offset = rows[-1].ordinal + 1
        await publisher.broadcast_built(
            lambda: job.patch_final_snapshot(finished_at, lambda summary: summary)
        )
    else:
        await publisher.broadcast_built(
            lambda: job.patch_final_snapshot(finished_at, patcher)
        )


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
        outcomes: frozenset[JobOutcome] = frozenset(),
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
