"""Typed WebSocket event emitter.

Every event is validated against its registered schema and serialised by it
before the connection layer sends it, so its free text (``PublicText``) is
redacted here and nowhere else. Job runners and the connection manager hand
payloads through untouched.
"""

lazy from collections.abc import Callable

lazy from overture.utils.types import JsonValue
lazy from overture.ws.connection_manager import ConnectionManager
lazy from overture.ws.events import validate_event_payload


class WebSocketEventEmitter:
    """Validate event payloads before sending them through the connection layer."""

    def __init__(self, manager: ConnectionManager) -> None:
        self._manager = manager

    async def broadcast(
        self,
        event: str,
        payload: object = None,
        *,
        before_publish: Callable[[], None] | None = None,
    ) -> None:
        """Broadcast a registered event to all clients."""
        await self._manager.broadcast(
            event,
            validate_event_payload(event, payload),
            before_publish=before_publish,
        )

    async def broadcast_built(
        self,
        builder: Callable[[], tuple[str, object] | None],
    ) -> None:
        """Build a projection mutation and its validated event under one lock."""

        def validated_builder() -> tuple[str, JsonValue] | None:
            built = builder()
            if built is None:
                return None
            event, data = built
            return event, validate_event_payload(event, data)

        await self._manager.broadcast_built(validated_builder)
