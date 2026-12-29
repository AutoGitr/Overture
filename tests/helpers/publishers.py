"""An event publisher for tests that run services without a WebSocket hub."""

lazy from overture.ws.events import validate_event_payload


class NullEventPublisher:
    """Check each event as the hub does, and send nothing."""

    def publish(self, event: str, payload: object = None) -> None:
        """Check *event* against its registered schema."""
        validate_event_payload(event, payload)
