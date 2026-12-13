"""Assets router - unified art and theme workflows and their schedules."""

lazy from fastapi import status

lazy from overture.dependencies import AssetsDep
lazy from overture.routers.auth import authenticated_router
lazy from overture.routers.parameters import ScheduleIdPath
lazy from overture.routers.responses import NAME_TAKEN
lazy from overture.schemas.asset_runs import (
    AssetsRequest,
    AssetsRunResponse,
    AssetsScheduleResponse,
    AssetsScheduleWrite,
    AssetsStopRequest,
)
lazy from overture.schemas.common import StatusResponse

router = authenticated_router(prefix="/assets", tags=["assets"])


@router.post("")
async def start_assets(body: AssetsRequest, assets: AssetsDep) -> AssetsRunResponse:
    """Start selected Assets jobs."""
    return assets.start_run(body)


@router.post("/stop")
async def stop_assets(
    assets: AssetsDep, body: AssetsStopRequest | None = None
) -> StatusResponse:
    """Stop running Assets jobs."""
    return assets.stop_run(body or AssetsStopRequest())


@router.get("/schedules")
async def list_assets_schedules(
    assets: AssetsDep,
) -> list[AssetsScheduleResponse]:
    """List saved assets schedules."""
    return await assets.schedules.all()


@router.post("/schedules", status_code=status.HTTP_201_CREATED, responses=NAME_TAKEN)
async def create_assets_schedule(
    body: AssetsScheduleWrite, assets: AssetsDep
) -> AssetsScheduleResponse:
    """Create a saved assets schedule."""
    return await assets.schedules.create(body)


@router.put("/schedules/{schedule_id}", responses=NAME_TAKEN)
async def update_assets_schedule(
    schedule_id: ScheduleIdPath, body: AssetsScheduleWrite, assets: AssetsDep
) -> AssetsScheduleResponse:
    """Update a saved assets schedule."""
    return await assets.schedules.update(schedule_id, body)


@router.delete("/schedules/{schedule_id}")
async def delete_assets_schedule(
    schedule_id: ScheduleIdPath, assets: AssetsDep
) -> StatusResponse:
    """Delete a saved assets schedule."""
    return await assets.schedules.delete(schedule_id)


@router.post("/schedules/{schedule_id}/run")
async def run_assets_schedule(
    schedule_id: ScheduleIdPath, assets: AssetsDep
) -> StatusResponse:
    """Queue a saved assets schedule for immediate execution."""
    return await assets.schedules.run_now(schedule_id)
