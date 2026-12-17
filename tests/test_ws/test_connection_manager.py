"""WebSocket connection manager behavior."""

lazy import asyncio
lazy import json
lazy from collections.abc import Mapping
lazy from datetime import datetime
lazy from pathlib import Path
lazy from typing import Any, override

lazy import pytest
lazy from uvicorn import Config

lazy from overture.config import Settings
lazy from overture.db.session import Database
lazy from overture.utils.time import utc_now
lazy from overture.utils.types import JsonValue
lazy from overture.ws import resync
lazy from overture.ws.connection_manager import (
    ClientConnection,
    ConnectionManager,
    SnapshotBuilder,
)
lazy from tests.conftest import FakeMediaServerProvider, FakeWebSocket
lazy from tests.helpers.runtime_helpers import NoopProviderRegistry, make_runtime
lazy from tests.helpers.waits import HANG_GUARD


async def test_connect_broadcast_and_disconnect(
    fake_websocket_factory: type[FakeWebSocket],
) -> None:
    manager = ConnectionManager()
    websocket = fake_websocket_factory()

    await manager.connect(websocket)
    assert websocket.accepted is True
    assert manager.active_connections == 1

    await manager.broadcast("schedules.changed", {"kind": "sync"})
    await asyncio.sleep(0)
    message = json.loads(websocket.sent_text[0])
    assert message["epoch"] == manager.epoch
    assert message["sequence"] == 1
    assert message["event"] == "schedules.changed"
    assert message["data"] == {"kind": "sync"}

    manager.disconnect(websocket)
    assert manager.active_connections == 0


@pytest.mark.parametrize("loop_name", ["asyncio", "auto"])
def test_connection_lifecycle_with_uvicorn_event_loop(
    fake_websocket_factory: type[FakeWebSocket], loop_name: str
) -> None:
    async def exercise() -> None:
        sent = asyncio.Event()

        class Socket(fake_websocket_factory):
            @override
            async def send_text(self, payload: str) -> None:
                await super().send_text(payload)
                sent.set()

        manager = ConnectionManager()
        websocket = Socket()
        try:
            await manager.connect(websocket)
            await manager.send_realtime_snapshot(websocket, FakeSnapshotBuilder())
            async with asyncio.timeout(1):
                await sent.wait()
            sent.clear()
            await manager.broadcast("schedules.changed", {"kind": "sync"})
            async with asyncio.timeout(1):
                await sent.wait()
            assert manager.active_connections == 1
            assert [json.loads(frame)["event"] for frame in websocket.sent_text] == [
                "realtime.snapshot",
                "schedules.changed",
            ]
        finally:
            await manager.close()
        assert manager.active_connections == 0
        assert websocket.closed is not None

    # Auto selects uvloop on Linux, matching the container's default command.
    config = Config(
        "overture.main:create_app", factory=True, loop=loop_name, log_config=None
    )
    with asyncio.Runner(loop_factory=config.get_loop_factory()) as runner:
        runner.run(exercise())


async def test_slow_snapshot_drops_dead_connection_without_blocking(
    fake_websocket_factory: type[FakeWebSocket],
) -> None:
    closed = asyncio.Event()

    class SlowWebSocket(fake_websocket_factory):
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
    websocket = SlowWebSocket()
    await manager.connect(websocket)

    await asyncio.wait_for(
        manager.send_realtime_snapshot(websocket, FakeSnapshotBuilder()),
        timeout=HANG_GUARD,
    )

    await asyncio.wait_for(closed.wait(), timeout=HANG_GUARD)
    assert manager.active_connections == 0
    await manager.close()


async def test_broadcast_updates_projection_before_assigning_sequence(
    fake_websocket_factory: type[FakeWebSocket],
) -> None:
    manager = ConnectionManager()
    websocket = fake_websocket_factory()
    projection_updates: list[tuple[int, str, object]] = []
    await manager.connect(websocket)

    def update_projection(event: str, data: object) -> None:
        projection_updates.append((manager.sequence, event, data))

    await manager.broadcast(
        "schedules.changed",
        {"kind": "sync"},
        before_publish=update_projection,
    )

    assert projection_updates == [(0, "schedules.changed", {"kind": "sync"})]
    await asyncio.sleep(0)
    assert json.loads(websocket.sent_text[0])["sequence"] == 1


async def test_broadcast_fans_out_without_waiting_for_each_client(
    fake_websocket_factory: type[FakeWebSocket],
) -> None:
    release_slow_client = asyncio.Event()
    fast_client_sent = asyncio.Event()

    class SlowWebSocket(fake_websocket_factory):
        @override
        async def send_text(self, payload: str) -> None:
            await release_slow_client.wait()
            await super().send_text(payload)

    class FastWebSocket(fake_websocket_factory):
        @override
        async def send_text(self, payload: str) -> None:
            await super().send_text(payload)
            fast_client_sent.set()

    manager = ConnectionManager()
    fast_websocket = FastWebSocket()
    slow_websocket = SlowWebSocket()
    await manager.connect(fast_websocket)
    await manager.connect(slow_websocket)

    broadcast = asyncio.create_task(
        manager.broadcast("schedules.changed", {"kind": "sync"})
    )
    await asyncio.wait_for(fast_client_sent.wait(), timeout=HANG_GUARD)

    assert len(fast_websocket.sent_text) == 1
    assert broadcast.done() is True

    release_slow_client.set()
    await broadcast


class FakeSnapshotBuilder:
    """A snapshot builder that records when its slow phase ran."""

    def __init__(self) -> None:
        self.gathered = 0

    def capture(self) -> Mapping[str, Any]:
        return {}

    async def gather(self) -> Mapping[str, Any]:
        self.gathered += 1
        return {"jobs": []}

    def finish(
        self,
        captured: Mapping[str, Any],
        gathered: Mapping[str, Any],
        epoch: str,
        sequence: int,
    ) -> dict[str, JsonValue]:
        return {"epoch": epoch, "sequence": sequence, **captured, **gathered}


async def test_send_realtime_snapshot_uses_current_watermark(
    fake_websocket_factory: type[FakeWebSocket],
) -> None:
    manager = ConnectionManager()
    websocket = fake_websocket_factory()
    await manager.connect(websocket)
    await manager.broadcast("schedules.changed", {"kind": "sync"})

    await manager.send_realtime_snapshot(websocket, FakeSnapshotBuilder())

    await asyncio.sleep(0)
    snapshot = json.loads(websocket.sent_text[-1])
    assert snapshot == {
        "epoch": manager.epoch,
        "sequence": 1,
        "event": "realtime.snapshot",
        "data": {"epoch": manager.epoch, "sequence": 1, "jobs": []},
    }


async def test_snapshot_does_not_cover_events_published_while_gathering(
    fake_websocket_factory: type[FakeWebSocket],
) -> None:
    gathering = asyncio.Event()
    release = asyncio.Event()

    class PausedSnapshotBuilder(FakeSnapshotBuilder):
        @override
        async def gather(self) -> Mapping[str, Any]:
            gathering.set()
            await release.wait()
            return {"jobs": []}

    manager = ConnectionManager()
    websocket = fake_websocket_factory()
    await manager.connect(websocket)

    sending = asyncio.create_task(
        manager.send_realtime_snapshot(websocket, PausedSnapshotBuilder())
    )
    await gathering.wait()
    await manager.broadcast("schedules.changed", {"kind": "sync"})
    release.set()
    await sending

    event, snapshot = (json.loads(message) for message in websocket.sent_text)
    assert event["sequence"] == 1
    assert snapshot["sequence"] == 0
    assert snapshot["data"]["sequence"] == 0


async def test_client_resync_delegates_to_snapshot_builder(
    tmp_path: Path,
    fake_websocket_factory: type[FakeWebSocket],
    fake_media_provider: FakeMediaServerProvider,
    *,
    app_config: Settings,
    database: Database,
) -> None:
    calls: list[tuple[ClientConnection, dict[str, JsonValue]]] = []

    class WebSockets(ConnectionManager):
        @override
        async def send_realtime_snapshot[CapturedT, GatheredT](
            self,
            websocket: ClientConnection,
            builder: SnapshotBuilder[CapturedT, GatheredT],
        ) -> None:
            captured = builder.capture()
            gathered = await builder.gather()
            calls.append(
                (
                    websocket,
                    builder.finish(captured, gathered, "epoch-1", 7),
                )
            )

    websocket = fake_websocket_factory()
    runtime = make_runtime(
        config_dir=tmp_path,
        websockets=WebSockets(),
        provider_registry=NoopProviderRegistry(fake_media_provider),
        app_config=app_config,
        database=database,
    )

    before = utc_now()
    await resync.send_client_resync(
        websocket, runtime.websockets, runtime.realtime_snapshot()
    )
    after = utc_now()

    assert [connection for connection, _ in calls] == [websocket]
    snapshot = calls[0][1]
    assert snapshot["epoch"] == "epoch-1"
    assert snapshot["sequence"] == 7
    sent = snapshot["server_time"]
    assert isinstance(sent, str)
    assert sent.endswith("Z")
    assert before <= datetime.fromisoformat(sent) <= after


async def test_a_revoked_session_loses_only_its_own_sockets(
    fake_websocket_factory: type[FakeWebSocket],
) -> None:
    manager = ConnectionManager()
    revoked, other_tab, someone_else = (fake_websocket_factory() for _ in range(3))
    await manager.connect(revoked, session_hash="revoked")
    await manager.connect(other_tab, session_hash="revoked")
    await manager.connect(someone_else, session_hash="kept")

    manager.revoke_session("revoked")
    await manager.broadcast("schedules.changed", {"kind": "sync"})
    await asyncio.sleep(0)

    assert manager.active_connections == 1
    assert [len(ws.sent_text) for ws in (revoked, other_tab, someone_else)] == [0, 0, 1]
    await manager.close()


async def test_a_built_event_is_sent_only_when_the_builder_produces_one(
    fake_websocket_factory: type[FakeWebSocket],
) -> None:
    manager = ConnectionManager()
    websocket = fake_websocket_factory()
    await manager.connect(websocket)

    assert not await manager.broadcast_built(lambda: None)
    assert await manager.broadcast_built(
        lambda: ("schedules.changed", {"kind": "assets"})
    )
    await asyncio.sleep(0)

    [message] = [json.loads(text) for text in websocket.sent_text]
    assert (message["sequence"], message["data"]) == (1, {"kind": "assets"})
    await manager.close()


async def test_a_built_snapshot_carries_the_watermark_it_was_captured_at() -> None:
    manager = ConnectionManager()
    await manager.broadcast("schedules.changed", {"kind": "sync"})

    snapshot = await manager.build_snapshot(FakeSnapshotBuilder())

    assert snapshot == {"epoch": manager.epoch, "sequence": 1, "jobs": []}


class SignallingWebSocket(FakeWebSocket):
    """A socket that announces each frame it is sent."""

    def __init__(self) -> None:
        super().__init__()
        self.received = asyncio.Event()

    @override
    async def send_text(self, payload: str) -> None:
        await super().send_text(payload)
        self.received.set()


async def test_keepalives_reach_every_open_socket() -> None:
    manager = ConnectionManager(ping_interval=0)
    websocket = SignallingWebSocket()
    await manager.connect(websocket)

    pinging = asyncio.create_task(manager.start_ping_loop())
    async with asyncio.timeout(1):
        await websocket.received.wait()
    pinging.cancel()

    assert json.loads(websocket.sent_text[0]) == {"event": "ping"}
    await manager.close()


async def test_a_stopping_service_refuses_new_sockets(
    fake_websocket_factory: type[FakeWebSocket],
) -> None:
    manager = ConnectionManager()
    await manager.close()

    with pytest.raises(RuntimeError, match="stopping"):
        await manager.connect(fake_websocket_factory())


async def test_a_snapshot_that_fails_to_build_is_logged(
    fake_websocket_factory: type[FakeWebSocket], caplog: pytest.LogCaptureFixture
) -> None:
    class Broken(FakeSnapshotBuilder):
        @override
        async def gather(self) -> Any:
            raise OSError("database unavailable")

    await resync.send_client_resync(
        fake_websocket_factory(), ConnectionManager(), Broken()
    )

    assert "Could not send a realtime snapshot" in caplog.text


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
    await manager.connect(BreakingWebSocket(ValueError("broken"), closing))

    await manager.broadcast("schedules.changed", {"kind": "sync"})
    for _ in range(5):
        await asyncio.sleep(0)

    assert manager.active_connections == 0
    assert logged in caplog.text
    await manager.close()


async def test_a_socket_that_fails_to_close_does_not_stop_the_shutdown(
    caplog: pytest.LogCaptureFixture,
) -> None:
    manager = ConnectionManager()
    broken = BreakingWebSocket(RuntimeError("gone"), ValueError("broken"))
    await manager.connect(broken)
    await asyncio.sleep(0)

    await manager.close()

    assert manager.active_connections == 0
    assert "WebSocket shutdown failed" in caplog.text


async def test_a_socket_closed_while_its_snapshot_was_built_gets_none(
    fake_websocket_factory: type[FakeWebSocket],
) -> None:
    manager = ConnectionManager()
    websocket = fake_websocket_factory()

    await manager.send_realtime_snapshot(websocket, FakeSnapshotBuilder())

    assert websocket.sent_text == []
