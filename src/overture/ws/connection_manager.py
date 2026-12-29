"""The WebSocket clients, and the numbered stream of events each is sent."""

lazy import asyncio
lazy import json
lazy import logging
lazy from collections.abc import Awaitable, Callable
lazy from dataclasses import dataclass, field
lazy from typing import Protocol
lazy from uuid import uuid4

lazy from fastapi import WebSocketDisconnect

lazy from overture.schemas.realtime import RealtimeSnapshot
lazy from overture.utils.types import JsonValue
lazy from overture.ws.events import validate_event_payload

logger = logging.getLogger(__name__)
_SEND_TIMEOUT_SECONDS = 5.0
_PING_INTERVAL_SECONDS = 30.0
_PING = '{"event": "ping"}'
#: The events that may wait for a slow client before it is dropped, to reconnect.
_MAX_MESSAGES = 128
_MAX_BYTES = 2 * 1024 * 1024


class ClientConnection(Protocol):
    """The WebSocket surface the event stream sends through.

    The connection layer only ever accepts a client and writes frames to it,
    so that is what it asks for. Declaring the parameters positionally keeps
    any conforming client - Starlette's ``WebSocket`` included - compatible
    regardless of what it names them.
    """

    async def accept(self) -> None:
        """Accept the client's connection."""
        ...

    async def close(self, code: int) -> None:
        """Close the connection with *code*."""
        ...

    async def send_text(self, data: str, /) -> None:
        """Send *data* as a text frame."""
        ...


#: Builds the realtime snapshot at an event-stream epoch and sequence. It reads
#: process-local state before it first waits: what is published after that is
#: newer than the snapshot, so the client applies it on top.
type SnapshotCapture = Callable[[str, int], Awaitable[RealtimeSnapshot]]


@dataclass(slots=True)
class _Connection:
    session_hash: str | None = None
    #: Set once the client may be sent anything, to what builds its first frame.
    admitted: asyncio.Future[SnapshotCapture] = field(
        default_factory=lambda: asyncio.get_running_loop().create_future()
    )
    close_code: int = 1013
    #: Frames waiting for the writer, each with its size in bytes.
    queue: asyncio.Queue[tuple[str, int]] = field(
        default_factory=lambda: asyncio.Queue(_MAX_MESSAGES)
    )
    queued_bytes: int = 0
    writer: asyncio.Task[None] = field(init=False)


class ConnectionManager:
    """Owns the open connections and publishes events to them."""

    def __init__(
        self,
        *,
        send_timeout: float = _SEND_TIMEOUT_SECONDS,
        ping_interval: float = _PING_INTERVAL_SECONDS,
    ) -> None:
        self._connections: dict[ClientConnection, _Connection] = {}
        self._writers: set[asyncio.Task[None]] = set()
        self._closed = False
        self._send_timeout = send_timeout
        self._ping_interval = ping_interval
        self._epoch = uuid4().hex
        self._sequence = 0

    async def connect(
        self, websocket: ClientConnection, *, session_hash: str | None = None
    ) -> None:
        """Accept a client, which is sent nothing until it is admitted."""
        if self._closed:
            raise RuntimeError("WebSocket service is stopping")
        await websocket.accept()
        state = _Connection(session_hash=session_hash)
        self._connections[websocket] = state
        state.writer = asyncio.create_task(self._write(websocket, state))
        self._writers.add(state.writer)
        state.writer.add_done_callback(self._writer_done)
        logger.debug("WebSocket connected (%d open)", len(self._connections))

    def admit(self, websocket: ClientConnection, capture: SnapshotCapture) -> None:
        """Send a client the snapshot *capture* builds, then every newer event."""
        state = self._connections.get(websocket)
        if state is not None:
            state.admitted.set_result(capture)

    def disconnect(self, websocket: ClientConnection) -> None:
        """Stop sending to a client."""
        state = self._connections.pop(websocket, None)
        if state is not None:
            state.writer.cancel()
        logger.debug("WebSocket disconnected (%d open)", len(self._connections))

    def revoke_session(self, session_hash: str) -> None:
        """Stop delivery to every socket authenticated by a revoked session."""
        for websocket, state in tuple(self._connections.items()):
            if state.session_hash == session_hash:
                state.close_code = 4001
                self.disconnect(websocket)

    def publish(self, event: str, payload: object = None) -> None:
        """Send a registered event to every client, checked against its schema.

        Its free text (``PublicText``) is redacted as the schema serialises it.
        """
        data = validate_event_payload(event, payload)
        self._sequence += 1
        message = self._event_message(event, data, self._sequence)
        size = len(message.encode("utf-8"))
        self._enqueue(message, size)

    def build_snapshot(self, capture: SnapshotCapture) -> Awaitable[RealtimeSnapshot]:
        """Build a snapshot as of the last event published."""
        return capture(self._epoch, self._sequence)

    def _enqueue(self, message: str, size: int) -> None:
        """Queue a frame of *size* bytes for each client, without waiting to send it."""
        for websocket, state in tuple(self._connections.items()):
            if state.queue.full() or state.queued_bytes + size > _MAX_BYTES:
                self.disconnect(websocket)
                continue
            state.queued_bytes += size
            state.queue.put_nowait((message, size))

    async def _write(self, websocket: ClientConnection, state: _Connection) -> None:
        try:
            snapshot = await self.build_snapshot(await state.admitted)
            await self._send(
                websocket,
                self._event_message(
                    "realtime.snapshot",
                    snapshot.model_dump(mode="json"),
                    snapshot.sequence,
                ),
            )
            while True:
                message, size = await state.queue.get()
                state.queued_bytes -= size
                await self._send(websocket, message)
        except TimeoutError, WebSocketDisconnect, RuntimeError:
            logger.debug("WebSocket writer disconnected")
        except Exception:
            logger.exception("WebSocket writer failed")
        finally:
            self._connections.pop(websocket, None)
            try:
                async with asyncio.timeout(self._send_timeout):
                    await websocket.close(code=state.close_code)
            except TimeoutError, WebSocketDisconnect, RuntimeError:
                logger.debug("WebSocket already closed")

    async def _send(self, websocket: ClientConnection, message: str) -> None:
        async with asyncio.timeout(self._send_timeout):
            await websocket.send_text(message)

    def _writer_done(self, task: asyncio.Task[None]) -> None:
        self._writers.discard(task)
        if not task.cancelled() and (failure := task.exception()) is not None:
            logger.error("WebSocket cleanup failed", exc_info=failure)

    async def close(self) -> None:
        """Cancel and await all connection writers."""
        self._closed = True
        self._connections.clear()
        tasks = tuple(self._writers)
        for task in tasks:
            task.cancel()
        for task in tasks:
            try:
                await task
            except asyncio.CancelledError:
                pass
            except Exception:
                logger.exception("WebSocket shutdown failed")

    def _event_message(self, event: str, data: JsonValue, sequence: int) -> str:
        """Serialize one sequenced server event envelope."""
        return json.dumps(
            {
                "epoch": self._epoch,
                "sequence": sequence,
                "event": event,
                "data": data,
            }
        )

    async def start_ping_loop(self) -> None:
        """Send keepalives through each connection's sole writer."""
        while True:
            await asyncio.sleep(self._ping_interval)
            self._enqueue(_PING, len(_PING))
