"""Event publishers for tests that run services without a WebSocket hub."""

lazy from collections.abc import Callable
lazy from typing import Any

lazy from overture.ws.events import validate_event_payload


class NullEventPublisher:
    """Apply projection updates the way the hub does, and send nothing."""

    async def broadcast(
        self,
        event: str,
        payload: Any = None,
        *,
        before_publish: Callable[[str, Any], None] | None = None,
    ) -> None:
        """Apply projection updates to the event as the hub sends it; send nothing."""
        data = validate_event_payload(event, payload)
        if before_publish is not None:
            before_publish(event, data)

    async def broadcast_built(
        self,
        builder: Callable[[], tuple[str, Any] | None],
    ) -> bool:
        """Run the projection builder and check its event, without sending it."""
        if (built := builder()) is None:
            return False
        validate_event_payload(*built)
        return True
