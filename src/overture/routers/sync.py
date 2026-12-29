"""Sync router - full syncs started by hand."""

lazy from overture.dependencies import SyncDep
lazy from overture.routers.auth import media_server_router
lazy from overture.schemas.common import StatusResponse
lazy from overture.schemas.sync import SyncRunRequest

router = media_server_router(prefix="/sync", tags=["sync"])


@router.post("/run")
async def run_sync(body: SyncRunRequest, sync: SyncDep) -> StatusResponse:
    """Trigger a full sync run."""
    return sync.run_sync(body)
