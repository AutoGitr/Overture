"""WebSocket connection manager behavior."""

lazy import asyncio
lazy import json
lazy from typing import override

lazy import pytest
lazy from pydantic import ValidationError
lazy from uvicorn import Config

lazy from overture.schemas.realtime import RealtimeSnapshot
lazy from overture.ws import connection_manager
lazy from overture.ws.connection_manager import ConnectionManager
lazy from tests.helpers.realtime import FakeWebSocket, join, snapshot_capture
lazy from tests.helpers.waits import HANG_GUARD


async def test_connect_publish_and_disconnect() -> None:
    manager = ConnectionManager()
    websocket = FakeWebSocket()

    await join(manager, websocket)
    assert websocket.accepted is True

    manager.publish("job.snapshot.cleared", {"kind": "sync"})
    await asyncio.sleep(0)
    _, sent = websocket.sent_text
    message = json.loads(sent)
    assert message.pop("epoch")
    assert message == {
        "sequence": 1,
        "event": "job.snapshot.cleared",
        "data": {"kind": "sync"},
    }

    manager.disconnect(websocket)
    manager.publish("job.snapshot.cleared", {"kind": "sync"})
    await manager.close()
    assert len(websocket.sent_text) == 2


@pytest.mark.parametrize("loop_name", ["asyncio", "auto"])
def test_connection_lifecycle_with_uvicorn_event_loop(loop_name: str) -> None:
    async def exercise() -> None:
        sent = asyncio.Event()

        class Socket(FakeWebSocket):
            @override
            async def send_text(self, payload: str) -> None:
                await super().send_text(payload)
                sent.set()

        manager = ConnectionManager()
        websocket = Socket()
        try:
            await join(manager, websocket)
            async with asyncio.timeout(1):
                await sent.wait()
            sent.clear()
            manager.publish("job.snapshot.cleared", {"kind": "sync"})
            async with asyncio.timeout(1):
                await sent.wait()
            assert [json.loads(frame)["event"] for frame in websocket.sent_text] == [
                "realtime.snapshot",
                "job.snapshot.cleared",
            ]
        finally:
            await manager.close()
        assert websocket.closed is not None

    # Auto selects uvloop on Linux, matching the container's default command.
    config = Config(
        "overture.main:create_app", factory=True, loop=loop_name, log_config=None
    )
    with asyncio.Runner(loop_factory=config.get_loop_factory()) as runner:
        runner.run(exercise())


async def test_slow_snapshot_drops_dead_connection_without_blocking() -> None:
    closed = asyncio.Event()

    class SlowWebSocket(FakeWebSocket):
        @override
        async def send_text(self, payload: str) -> None:
            await asyncio.Event().wait()

        @override
        async def close(
            self, code: int | None = None, reason: str | None = None
        ) -> None:
            await super().close(code, reason)
            closed.set()

    manager = ConnectionManager(send_timeout=0.01)
    await join(manager, SlowWebSocket())

    await asyncio.wait_for(closed.wait(), timeout=HANG_GUARD)
    await manager.close()


async def test_publishing_fans_out_without_waiting_for_each_client() -> None:
    release_slow_client = asyncio.Event()
    fast_client_sent = asyncio.Event()

    class SlowWebSocket(FakeWebSocket):
        @override
        async def send_text(self, payload: str) -> None:
            await release_slow_client.wait()
            await super().send_text(payload)

    class FastWebSocket(FakeWebSocket):
        @override
        async def send_text(self, payload: str) -> None:
            await super().send_text(payload)
            if len(self.sent_text) == 2:
                fast_client_sent.set()

    manager = ConnectionManager()
    fast_websocket = FastWebSocket()
    slow_websocket = SlowWebSocket()
    await join(manager, fast_websocket)
    await join(manager, slow_websocket)

    manager.publish("job.snapshot.cleared", {"kind": "sync"})
    await asyncio.wait_for(fast_client_sent.wait(), timeout=HANG_GUARD)

    assert len(fast_websocket.sent_text) == 2
    assert slow_websocket.sent_text == []
    release_slow_client.set()
    await manager.close()


async def test_what_is_published_while_the_snapshot_builds_follows_it() -> None:
    gathering = asyncio.Event()
    release = asyncio.Event()

    async def paused(epoch: str, sequence: int) -> RealtimeSnapshot:
        gathering.set()
        await release.wait()
        return await snapshot_capture()(epoch, sequence)

    manager = ConnectionManager()
    websocket = FakeWebSocket()
    manager.publish("job.snapshot.cleared", {"kind": "sync"})
    await join(manager, websocket, paused)
    await gathering.wait()
    manager.publish("job.snapshot.cleared", {"kind": "sync"})
    release.set()
    await asyncio.sleep(0)

    snapshot, event = (json.loads(message) for message in websocket.sent_text)
    assert (snapshot["event"], snapshot["sequence"]) == ("realtime.snapshot", 1)
    assert snapshot["data"]["sequence"] == 1
    assert (event["event"], event["sequence"]) == ("job.snapshot.cleared", 2)
    assert event["epoch"] == snapshot["epoch"] == snapshot["data"]["epoch"]
    await manager.close()


async def test_a_client_not_admitted_yet_is_sent_nothing() -> None:
    manager = ConnectionManager()
    websocket = FakeWebSocket()
    await manager.connect(websocket, session_hash="revoked")
    manager.publish("job.snapshot.cleared", {"kind": "sync"})
    await asyncio.sleep(0)

    manager.revoke_session("revoked")
    manager.admit(websocket, snapshot_capture())
    # The route lets go of its client too, however the client was lost.
    manager.disconnect(websocket)
    await asyncio.sleep(0)

    assert websocket.sent_text == []
    assert websocket.closed == (4001, None)


async def test_a_revoked_session_loses_only_its_own_sockets() -> None:
    manager = ConnectionManager()
    revoked, other_tab, someone_else = (FakeWebSocket() for _ in range(3))
    await join(manager, revoked, session_hash="revoked")
    await join(manager, other_tab, session_hash="revoked")
    await join(manager, someone_else, session_hash="kept")

    await asyncio.sleep(0)
    manager.revoke_session("revoked")
    manager.publish("job.snapshot.cleared", {"kind": "sync"})
    await asyncio.sleep(0)

    assert [len(ws.sent_text) for ws in (revoked, other_tab, someone_else)] == [1, 1, 2]
    await manager.close()


class SignallingWebSocket(FakeWebSocket):
    """A socket that announces each frame it is sent."""

    def __init__(self) -> None:
        super().__init__()
        self.received = asyncio.Event()

    @override
    async def send_text(self, payload: str) -> None:
        await super().send_text(payload)
        if payload == '{"event": "ping"}':
            self.received.set()


async def test_keepalives_reach_every_open_socket() -> None:
    manager = ConnectionManager(ping_interval=0)
    websocket = SignallingWebSocket()
    await join(manager, websocket)

    pinging = asyncio.create_task(manager.start_ping_loop())
    async with asyncio.timeout(1):
        await websocket.received.wait()
    pinging.cancel()

    await manager.close()


async def test_a_stopping_service_refuses_new_sockets() -> None:
    manager = ConnectionManager()
    await manager.close()

    with pytest.raises(RuntimeError, match="stopping"):
        await manager.connect(FakeWebSocket())


async def test_a_client_whose_snapshot_fails_is_dropped_to_reconnect(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def broken(_epoch: str, _sequence: int) -> RealtimeSnapshot:
        raise OSError("database unavailable")

    websocket = FakeWebSocket()
    manager = ConnectionManager()
    await join(manager, websocket, broken)
    await asyncio.sleep(0)

    assert "database unavailable" in caplog.text
    assert websocket.closed == (1013, None)
    await manager.close()


class BreakingWebSocket(FakeWebSocket):
    """A socket whose send, and optionally whose close, fails."""

    def __init__(self, sending: Exception, closing: Exception) -> None:
        super().__init__()
        self.sending = sending
        self.closing = closing

    @override
    async def send_text(self, payload: str) -> None:
        raise self.sending

    @override
    async def close(self, code: int | None = None, reason: str | None = None) -> None:
        raise self.closing


@pytest.mark.parametrize(
    ("closing", "logged"),
    [
        (RuntimeError("gone"), "WebSocket writer failed"),
        (ValueError("broken"), "WebSocket cleanup failed"),
    ],
)
async def test_a_socket_that_breaks_while_sending_is_dropped(
    caplog: pytest.LogCaptureFixture, closing: Exception, logged: str
) -> None:
    manager = ConnectionManager()
    await join(manager, BreakingWebSocket(ValueError("broken"), closing))

    for _ in range(5):
        await asyncio.sleep(0)

    assert logged in caplog.text
    await manager.close()


async def test_a_socket_that_fails_to_close_does_not_stop_the_shutdown(
    caplog: pytest.LogCaptureFixture,
) -> None:
    manager = ConnectionManager()
    broken = BreakingWebSocket(RuntimeError("gone"), ValueError("broken"))
    await join(manager, broken)
    await asyncio.sleep(0)

    await manager.close()

    assert "WebSocket shutdown failed" in caplog.text


async def test_a_snapshot_larger_than_a_clients_backlog_is_sent_whole(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A long download queue must not keep every browser from connecting."""
    monkeypatch.setattr(connection_manager, "_MAX_BYTES", 200)
    manager = ConnectionManager()
    websocket = FakeWebSocket()
    await join(manager, websocket)

    manager.publish("collections.changed")
    await asyncio.sleep(0)

    events = [json.loads(message)["event"] for message in websocket.sent_text]
    assert events == ["realtime.snapshot", "collections.changed"]
    await manager.close()


async def test_what_reaches_a_client_is_checked_and_redacted() -> None:
    manager = ConnectionManager()
    websocket = FakeWebSocket()
    await join(manager, websocket)

    manager.publish(
        "media-server.status",
        {
            "server_id": 1,
            "title": "Plex",
            "state": "unreachable",
            "message": "GET /?X-Plex-Token=hunter2 failed",
        },
    )
    with pytest.raises(ValidationError):
        manager.publish("job.snapshot.cleared", {"kind": "x"})
    await asyncio.sleep(0)

    message = json.loads(websocket.sent_text[1])
    assert message["data"] == {
        "server_id": 1,
        "title": "Plex",
        "state": "unreachable",
        "message": "GET /?X-Plex-Token=[REDACTED] failed",
    }
    await manager.close()
