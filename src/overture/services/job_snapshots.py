"""The runs job slots keep: what clients read and clear, and late patches."""

lazy from collections.abc import Mapping
lazy from itertools import batched

lazy from sqlmodel import select, update

lazy from overture.db.models.job_result import JobResult
lazy from overture.db.session import CHUNK_SIZE, Database
lazy from overture.domain import JobKind, JobOutcome
lazy from overture.jobs import results as job_results
lazy from overture.jobs.registry import Jobs
lazy from overture.jobs.slot import JobSlot
lazy from overture.schemas.base import StrictBaseModel
lazy from overture.schemas.common import StatusResponse
lazy from overture.schemas.job_snapshots import (
    FindingSelection,
    JobLogPage,
    JobResults,
)
lazy from overture.utils.errors import ConflictError, NotFoundError
lazy from overture.ws.events import EventPublisher


async def chosen_findings[T: StrictBaseModel](
    job: JobSlot, chosen: FindingSelection, finding: type[T], *, database: Database
) -> dict[int, T]:
    """Return the *chosen* findings of the result *job* shows, by their places.

    Raises:
        ConflictError: When it shows another run, or the run has no such finding.
    """
    async with database.read_session() as session:
        rows = await session.exec(
            select(JobResult).where(JobResult.run_id == chosen.run_id)
        )
        stored = {row.ordinal: row.payload for row in rows}
    if job.final_for(chosen.run_id) is None or not stored.keys() >= {*chosen.findings}:
        raise ConflictError("The results have changed; reopen the popup")
    return {place: finding.model_validate(stored[place]) for place in chosen.findings}


async def update_findings(
    job: JobSlot,
    run_id: str,
    findings: Mapping[int, StrictBaseModel],
    *,
    database: Database,
    publisher: EventPublisher,
) -> None:
    """Store changed *findings* of a run at their places, then notify clients.

    Nothing is kept once *job* shows another result. Clients are told by the
    run's terminal event sent again, which has them read the findings anew.
    """
    if job.final_for(run_id) is None:
        return
    for batch in batched(findings.items(), CHUNK_SIZE, strict=False):
        rows = [
            {
                "run_id": run_id,
                "ordinal": place,
                "payload": finding.model_dump(mode="json"),
            }
            for place, finding in batch
        ]
        async with database.write_session() as session:
            await session.exec(update(JobResult), params=rows)
    if (final := job.final_for(run_id)) is not None:
        publisher.publish("job", final)


class JobSnapshots:
    """What clients stop, read and clear of the runs each job slot keeps."""

    def __init__(self, *, jobs: Jobs, database: Database) -> None:
        self._jobs = jobs
        self._database = database

    def stop(self, kind: JobKind) -> StatusResponse:
        """Stop the running job of *kind*, if there is one."""
        return StatusResponse.stop(stopping=self._jobs[kind].stop())

    async def clear(self, run_id: str) -> None:
        """Clear a run's result everywhere it is shown.

        Raises:
            NotFoundError: When another run's result has replaced it.
        """
        if not any([await slot.clear(run_id) for slot in self._jobs]):
            raise NotFoundError("Job results are no longer available")

    async def results(self, run_id: str) -> JobResults:
        """Return every retained finding of a run, in the order found."""
        await self._flush(run_id)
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
        await self._flush(run_id)
        return await job_results.log_page(
            self._database,
            run_id,
            offset,
            limit,
            outcomes=outcomes,
            hidden_servers=hidden_servers,
        )

    async def _flush(self, run_id: str) -> None:
        """Have a run still going write what it has announced, before it is read."""
        for slot in self._jobs:
            if slot.job is not None and slot.job.run_id == run_id:
                await slot.job.flush()
