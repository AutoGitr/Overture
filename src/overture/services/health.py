"""System health and status services."""

lazy import asyncio
lazy import logging
lazy from typing import Protocol

lazy from overture.media_servers.registry import ProviderRegistry
lazy from overture.schemas.settings import ConnectivityStatusResponse
lazy from overture.utils.failures import attempt

logger = logging.getLogger(__name__)


class ConnectivityProbe(Protocol):
    """Anything whose reachability the status endpoint reports."""

    async def test_connection(self) -> bool:
        """Return whether the service answers."""
        ...


async def check_media_server_connection(provider_registry: ProviderRegistry) -> bool:
    """Check that every configured media server is reachable.

    Each server's answer is recorded in its health, which tells clients.
    """
    if not provider_registry.configured:
        return False
    answers = await asyncio.gather(
        *(provider.test_connection() for provider in provider_registry.providers())
    )
    return all(answers)


async def get_service_status(
    provider_registry: ProviderRegistry,
    tmdb_client: ConnectivityProbe,
) -> ConnectivityStatusResponse:
    """Probe all external services and report which are reachable."""
    statuses = await asyncio.gather(
        attempt(
            "The media server connectivity check",
            check_media_server_connection(provider_registry),
        ),
        attempt("The TMDB connectivity check", tmdb_client.test_connection()),
    )
    return ConnectivityStatusResponse(
        media_server=statuses[0] is True, tmdb=statuses[1] is True
    )
