"""System health and status services."""

lazy import asyncio
lazy import logging

lazy from overture import protocols
lazy from overture.media_servers.errors import MediaServerError
lazy from overture.media_servers.registry import Provider, ProviderRegistry
lazy from overture.schemas.settings import ConnectivityStatusResponse
lazy from overture.utils.failures import attempt

logger = logging.getLogger(__name__)


async def check_media_server_connection(provider_registry: ProviderRegistry) -> bool:
    """Check that every configured media server is reachable.

    Each server's answer is recorded in its health, which tells clients.
    """
    if not provider_registry.configured:
        return False
    answers = await asyncio.gather(
        *(_answers(provider) for provider in provider_registry.providers())
    )
    return all(answers)


async def _answers(provider: Provider) -> bool:
    try:
        return await provider.test_connection()
    except MediaServerError as e:
        logger.warning("%s check failed: %s", provider.server.title, e)
        return False


async def get_service_status(
    provider_registry: ProviderRegistry,
    tmdb_client: protocols.ConnectivityProbe,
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
