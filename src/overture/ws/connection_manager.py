"""WebSocket ConnectionManager - broadcasts events to all connected clients.

This is the transport. Events arrive already validated and redacted by
:class:`~overture.ws.emitter.WebSocketEventEmitter`, and the realtime snapshot
redacts itself as it is serialised. Nothing here inspects a payload, so
redaction happens once rather than on every hop it takes.
"""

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


@dataclass(slots=True)
class _Connection:
    session_hash: str | None = None
    close_code: int = 1013
    #: Frames waiting for the writer, each with the bytes it counts for.
    queue: asyncio.Queue[tuple[str, int]] = field(
        default_factory=lambda: asyncio.Queue(_MAX_MESSAGES)
    )
    queued_bytes: int = 0
    writer: asyncio.Task[None] | None = None


type EventBuilder = Callable[[], tuple[str, JsonValue] | None]

#: Builds the realtime snapshot at an event-stream epoch and sequence. The call
#: reads process-local state while the stream is paused; awaiting what it
#: returns reads the rest. Events published meanwhile are newer than the
#: snapshot, so the client replays them instead of taking them as included.
type SnapshotCapture = Callable[[str, int], Awaitable[RealtimeSnapshot]]


class ConnectionManager:
    """Manages WebSocket connections and broadcasts events."""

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
        self._event_lock = asyncio.Lock()
        self._epoch = uuid4().hex
        self._sequence = 0

    async def connect(
        self, websocket: ClientConnection, *, session_hash: str | None = None
    ) -> None:
        """Accept a client and start sending it events."""
        if self._closed:
            raise RuntimeError("WebSocket service is stopping")
        await websocket.accept()
        state = _Connection(session_hash=session_hash)
        self._connections[websocket] = state
        state.writer = asyncio.create_task(self._write(websocket, state))
        self._writers.add(state.writer)
        state.writer.add_done_callback(self._writer_done)
        logger.debug("WebSocket connected (%d open)", len(self._connections))

    def disconnect(self, websocket: ClientConnection) -> None:
        """Stop sending to a client."""
        state = self._connections.pop(websocket, None)
        if state is not None and state.writer is not None:
            state.writer.cancel()
        logger.debug("WebSocket disconnected (%d open)", len(self._connections))

    def revoke_session(self, session_hash: str) -> None:
        """Stop delivery to every socket authenticated by a revoked session."""
        for websocket, state in tuple(self._connections.items()):
            if state.session_hash == session_hash:
                state.close_code = 4001
                self.disconnect(websocket)

    async def broadcast(
        self,
        event: str,
        data: JsonValue = None,
        *,
        before_publish: Callable[[], None] | None = None,
    ) -> None:
        """Send an event to all connected clients."""
        async with self._event_lock:
            if before_publish is not None:
                before_publish()
            self._broadcast_unlocked(event, data)

    async def broadcast_built(self, builder: EventBuilder) -> None:
        """Mutate a projection and broadcast its resulting event under one lock."""
        async with self._event_lock:
            if (built := builder()) is not None:
                self._broadcast_unlocked(*built)

    async def build_snapshot(self, capture: SnapshotCapture) -> RealtimeSnapshot:
        """Build a snapshot without covering events published during its I/O."""
        async with self._event_lock:
            snapshot = capture(self._epoch, self._sequence)
        return await snapshot

    async def send_snapshot(
        self, websocket: ClientConnection, capture: SnapshotCapture
    ) -> None:
        """Send one coherent realtime snapshot to a reconnecting browser.

        A client that never receives its snapshot cannot apply any event, so a
        failure here is what leaves a browser silently stale. It is logged
        rather than raised, and the client retries on its own backoff.
        """
        try:
            snapshot = await self.build_snapshot(capture)
        except Exception:
            logger.exception("Could not send a realtime snapshot to a client")
            return
        message = self._event_message(
            "realtime.snapshot", snapshot.model_dump(mode="json"), snapshot.sequence
        )
        # It lists every waiting download, so it can be larger than all the
        # events a client may fall behind by, and counts for none of them.
        self._enqueue(websocket, message, 0)

    def _enqueue(self, websocket: ClientConnection, message: str, size: int) -> None:
        """Queue one frame, counting for *size* bytes, without waiting to send it."""
        state = self._connections.get(websocket)
        if state is None:
            return
        if state.queue.full() or state.queued_bytes + size > _MAX_BYTES:
            self.disconnect(websocket)
            return
        state.queued_bytes += size
        state.queue.put_nowait((message, size))

    async def _write(self, websocket: ClientConnection, state: _Connection) -> None:
        try:
            while True:
                message, size = await state.queue.get()
                try:
                    async with asyncio.timeout(self._send_timeout):
                        await websocket.send_text(message)
                finally:
                    state.queued_bytes -= size
                    state.queue.task_done()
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

    def _writer_done(self, task: asyncio.Task[None]) -> None:
        self._writers.discard(task)
        if not task.cancelled() and (failure := task.exception()) is not None:
            logger.error("WebSocket cleanup failed", exc_info=failure)

    async def close(self) -> None:
        """Cancel and await all connection writers."""
        self._closed = True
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
        self._connections.clear()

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

    def _broadcast_unlocked(self, event: str, data: JsonValue) -> None:
        """Broadcast one event while the caller holds the event-stream lock."""
        self._sequence += 1
        message = self._event_message(event, data, self._sequence)
        size = len(message.encode("utf-8"))
        for websocket in tuple(self._connections):
            self._enqueue(websocket, message, size)

    async def start_ping_loop(self) -> None:
        """Send keepalives through each connection's sole writer."""
        while True:
            await asyncio.sleep(self._ping_interval)
            for websocket in tuple(self._connections):
                self._enqueue(websocket, _PING, len(_PING))
