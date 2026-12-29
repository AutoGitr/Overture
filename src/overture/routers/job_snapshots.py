"""Job run routes: stopping a run, its retained results and log, and clearing them."""

lazy from typing import Annotated

lazy from fastapi import Path, Query

lazy from overture.dependencies import JobSnapshotsDep
lazy from overture.domain import JobKind, JobOutcome
lazy from overture.routers.auth import authenticated_router
lazy from overture.schemas.common import Status, StatusResponse
lazy from overture.schemas.job_snapshots import (
    JobLogPage,
    JobResults,
)

router = authenticated_router(prefix="/job-snapshots", tags=["job-snapshots"])


JobKindPath = Annotated[JobKind, Path(description="Job kind")]

#: A retained job run's identifier.
RunIdPath = Annotated[str, Path(description="Job run ID")]


@router.delete("/{run_id}")
async def clear_job_snapshot(
    run_id: RunIdPath, snapshots: JobSnapshotsDep
) -> StatusResponse:
    """Clear a finished run's result, unless another run has replaced it."""
    await snapshots.clear(run_id)
    return StatusResponse(status=Status.CLEARED)


@router.post("/{kind}/stop")
async def stop_job(kind: JobKindPath, snapshots: JobSnapshotsDep) -> StatusResponse:
    """Stop the running job of a kind, whose last event then says how far it got."""
    return snapshots.stop(kind)


@router.get("/results/{run_id}")
async def get_job_results(run_id: RunIdPath, snapshots: JobSnapshotsDep) -> JobResults:
    """Return every retained finding of a run, in the order found."""
    return await snapshots.results(run_id)


@router.get("/log/{run_id}")
async def get_job_log(
    run_id: RunIdPath,
    snapshots: JobSnapshotsDep,
    *,
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=500)] = 200,
    outcome: Annotated[
        list[JobOutcome] | None, Query(description="Only lines of these outcomes.")
    ] = None,
    hide_server: Annotated[
        list[int] | None,
        Query(description="No lines about these media servers, by number."),
    ] = None,
) -> JobLogPage:
    """Return an ordered, bounded page of a retained run's progress log."""
    return await snapshots.log_page(
        run_id,
        offset,
        limit,
        outcomes=frozenset(outcome or ()),
        hidden_servers=frozenset(hide_server or ()),
    )
