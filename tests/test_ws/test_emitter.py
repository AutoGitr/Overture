"""Coverage for WebSocketEventEmitter payload validation delegation."""

lazy from collections.abc import Callable
lazy from typing import Any

lazy import pytest
lazy from pydantic import ValidationError

lazy from overture.domain import JobOutcome
lazy from overture.jobs.progress_log import log_entry
lazy from overture.utils.types import JsonValue
lazy from overture.ws.connection_manager import ConnectionManager, EventBuilder
lazy from overture.ws.emitter import WebSocketEventEmitter
lazy from tests.helpers.runtime_helpers import job_payload


def _emitter(
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[WebSocketEventEmitter, dict[str, Any]]:
    """Build a real ConnectionManager with its network-facing methods stubbed.

    A real instance is used (rather than a duck-typed fake) so it satisfies
    WebSocketEventEmitter's concrete `ConnectionManager` constructor type
    under static type checking.
    """
    manager = ConnectionManager()
    recorded: dict[str, Any] = {"broadcast": [], "built": []}

    async def fake_broadcast(
        event: str,
        data: JsonValue = None,
        *,
        before_publish: Callable[[], None] | None = None,
    ) -> None:
        recorded["broadcast"].append(
            {"event": event, "data": data, "before_publish": before_publish}
        )

    async def fake_broadcast_built(builder: EventBuilder) -> None:
        recorded["built"].append(builder())

    monkeypatch.setattr(manager, "broadcast", fake_broadcast)
    monkeypatch.setattr(manager, "broadcast_built", fake_broadcast_built)

    return WebSocketEventEmitter(manager), recorded


async def test_broadcast_validates_payload_and_delegates_to_manager(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    emitter, recorded = _emitter(monkeypatch)

    await emitter.broadcast("ping")

    assert recorded["broadcast"] == [
        {"event": "ping", "data": None, "before_publish": None}
    ]


async def test_a_built_event_is_validated_as_it_is_built(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    emitter, recorded = _emitter(monkeypatch)

    await emitter.broadcast_built(lambda: None)
    await emitter.broadcast_built(lambda: ("schedules.changed", {"kind": "sync"}))
    with pytest.raises(ValidationError):
        await emitter.broadcast_built(lambda: ("schedules.changed", {"kind": "x"}))

    assert recorded["built"] == [None, ("schedules.changed", {"kind": "sync"})]


async def test_emitter_is_the_redaction_boundary_for_typed_events(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Payloads are redacted once, here, before anything reaches the socket.

    The connection layer transports whatever it is handed, so a secret that
    survives this call survives all the way to the browser.
    """
    emitter, recorded = _emitter(monkeypatch)

    await emitter.broadcast(
        "assets.art.progress",
        job_payload(
            "assets.art.progress",
            {"log": log_entry(JobOutcome.ERROR, "Movie", "token=hunter2")},
        ),
    )

    delivered = recorded["broadcast"][0]["data"]
    assert "hunter2" not in str(delivered)
    assert "[REDACTED]" in str(delivered)


async def test_field_names_of_a_typed_event_are_data_not_secrets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    emitter, recorded = _emitter(monkeypatch)

    await emitter.broadcast(
        "media-server.status",
        {
            "server_id": 1,
            "title": "Plex",
            "state": "unreachable",
            "message": "GET /?X-Plex-Token=hunter2 failed",
        },
    )

    assert recorded["broadcast"][0]["data"] == {
        "server_id": 1,
        "title": "Plex",
        "state": "unreachable",
        "message": "GET /?X-Plex-Token=[REDACTED] failed",
    }
