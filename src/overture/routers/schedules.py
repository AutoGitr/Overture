"""Schedules router - the saved Assets and sync schedules."""

lazy from fastapi import status

lazy from overture.dependencies import SchedulesDep
lazy from overture.routers.auth import authenticated_router
lazy from overture.routers.parameters import ScheduleIdPath
lazy from overture.routers.responses import NAME_TAKEN, errors
lazy from overture.schemas.common import StatusResponse
lazy from overture.schemas.schedules import ScheduleRead, ScheduleWrite

router = authenticated_router(prefix="/schedules", tags=["schedules"])


@router.get("")
async def list_schedules(schedules: SchedulesDep) -> list[ScheduleRead]:
    """List the saved schedules; sync schedules need a media server."""
    return await schedules.all()


@router.post("", status_code=status.HTTP_201_CREATED, responses=NAME_TAKEN)
async def create_schedule(body: ScheduleWrite, schedules: SchedulesDep) -> ScheduleRead:
    """Save a new schedule."""
    return await schedules.create(body)


@router.put("/{schedule_id}", responses=NAME_TAKEN)
async def update_schedule(
    schedule_id: ScheduleIdPath, body: ScheduleWrite, schedules: SchedulesDep
) -> ScheduleRead:
    """Update a saved schedule, which keeps its kind."""
    return await schedules.update(schedule_id, body)


@router.delete("/{schedule_id}")
async def delete_schedule(
    schedule_id: ScheduleIdPath, schedules: SchedulesDep
) -> StatusResponse:
    """Delete a saved schedule."""
    return await schedules.delete(schedule_id)


@router.post(
    "/{schedule_id}/run",
    responses=errors({409: "A sync needs a media server, and none is configured"}),
)
async def run_schedule(
    schedule_id: ScheduleIdPath, schedules: SchedulesDep
) -> StatusResponse:
    """Queue a saved schedule for immediate execution."""
    return await schedules.run_now(schedule_id)
