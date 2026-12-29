"""Realtime snapshots for tests of the connections that send them."""

lazy from collections.abc import Sequence

lazy from overture.schemas.catalog import CatalogStatus
lazy from overture.schemas.downloads import DownloadEvent
lazy from overture.schemas.realtime import RealtimeSnapshot
lazy from overture.utils.time import utc_now
lazy from overture.ws.connection_manager import (
    ClientConnection,
    ConnectionManager,
    SnapshotCapture,
)


def snapshot_capture(downloads: Sequence[DownloadEvent] = ()) -> SnapshotCapture:
    """Return what captures an application that only runs *downloads*."""

    async def capture(epoch: str, sequence: int) -> RealtimeSnapshot:
        return RealtimeSnapshot(
            epoch=epoch,
            sequence=sequence,
            server_time=utc_now(),
            app_version="1.0.0",
            timezone="UTC",
            jobs=[],
            downloads=list(downloads),
            catalog_status=CatalogStatus(
                enabled=False,
                repo_url="https://example.test/repo.git",
                catalog_url="https://example.test/catalog.jsonl",
            ),
            media_servers=[],
        )

    return capture


async def join(
    manager: ConnectionManager,
    websocket: ClientConnection,
    capture: SnapshotCapture | None = None,
    *,
    session_hash: str | None = None,
) -> None:
    """Connect *websocket* and admit it to the event stream."""
    await manager.connect(websocket, session_hash=session_hash)
    manager.admit(websocket, capture or snapshot_capture())


class FakeWebSocket:
    """A connected browser that keeps what it is sent."""

    def __init__(self) -> None:
        self.accepted = False
        self.closed: tuple[int | None, str | None] | None = None
        self.sent_text: list[str] = []

    async def accept(self) -> None:
        self.accepted = True

    async def close(self, code: int | None = None, reason: str | None = None) -> None:
        self.closed = (code, reason)

    async def send_text(self, payload: str) -> None:
        self.sent_text.append(payload)
