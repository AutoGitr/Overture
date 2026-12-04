"""Minimal structural interfaces for runtime-injected services."""

lazy from collections.abc import Callable
lazy from typing import Any, Protocol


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

    async def close(self, code: int = 1000) -> None:
        """Close the connection with *code*."""
        ...

    async def send_text(self, data: str, /) -> None:
        """Send *data* as a text frame."""
        ...

    async def send_json(self, data: Any, /) -> None:
        """Send *data* as JSON."""
        ...


class ConnectivityProbe(Protocol):
    """Anything whose reachability the status endpoint reports."""

    async def test_connection(self) -> bool:
        """Return whether the service answers."""
        ...


class EventPublisher(Protocol):
    """Publishes validated events to connected clients."""

    async def broadcast(
        self,
        event: str,
        payload: Any = None,
        *,
        before_publish: Callable[[str, Any], None] | None = None,
    ) -> None:
        """Publish *event* with *payload*, calling *before_publish* just before."""
        ...

    async def broadcast_built(
        self,
        builder: Callable[[], tuple[str, Any] | None],
    ) -> bool:
        """Publish the event *builder* returns, if any, and return whether it did."""
        ...
