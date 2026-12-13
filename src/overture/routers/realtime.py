"""Realtime snapshot route."""

lazy from overture.dependencies import RealtimeSnapshotDep, WebSocketsDep
lazy from overture.routers.auth import authenticated_router
lazy from overture.schemas.realtime import RealtimeSnapshot

router = authenticated_router(prefix="/realtime", tags=["realtime"])


@router.get("/snapshot")
async def get_realtime_snapshot(
    websockets: WebSocketsDep, snapshot: RealtimeSnapshotDep
) -> RealtimeSnapshot:
    """Return the current process-local realtime state."""
    payload = await websockets.build_snapshot(snapshot)
    return RealtimeSnapshot.model_validate(payload)
