"""WebSocket client-resync helpers."""

lazy import logging

lazy from overture.protocols import ClientConnection
lazy from overture.ws.connection_manager import ConnectionManager, SnapshotBuilder

logger = logging.getLogger(__name__)


async def send_client_resync[CapturedT, GatheredT](
    websocket: ClientConnection,
    websockets: ConnectionManager,
    snapshot: SnapshotBuilder[CapturedT, GatheredT],
) -> None:
    """Send one coherent realtime snapshot to a reconnecting client.

    A client that never receives its snapshot cannot apply any event, so a
    failure here is what leaves a browser silently stale. It is logged rather
    than raised, and the client retries on its own backoff.
    """
    try:
        await websockets.send_realtime_snapshot(websocket, snapshot)
    except Exception:
        logger.exception("Could not send a realtime snapshot to a reconnecting client")
