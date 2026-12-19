"""Fetching remote artwork for comparison, and a bounded cache of its pHashes.

Matching fetches the same candidate images again and again, so each URL's
pHash is cached with per-URL stampede protection: concurrent match jobs do not
re-fetch and re-hash the same image.
"""

lazy import logging

lazy from overture.config import Settings
lazy from overture.integrations.proxy import ProxyClientManager
lazy from overture.media_servers.registry import ProviderRegistry
lazy from overture.services.image_workers import ImageWorkers
lazy from overture.utils.cache import AsyncMemoizer
lazy from overture.utils.failures import EXPECTED_ERRORS
lazy from overture.utils.image_fetch import FetchedImage, fetch_image

logger = logging.getLogger(__name__)


async def fetch_art(
    url: str,
    *,
    provider_registry: ProviderRegistry,
    image_clients: ProxyClientManager,
    app_config: Settings,
) -> FetchedImage:
    """Fetch an artwork image for comparison.

    Only the configured media server's own URLs may resolve to a private
    address, and only they carry its credentials.
    """
    return await fetch_image(
        url,
        await image_clients.get_client(url),
        # Mediux makes its smaller renditions in AVIF only.
        allow_generic_image=True,
        allow_private=app_config.is_trusted_media_server_url(url),
        headers=provider_registry.download_headers(url),
    )


class ArtMatcherCache:
    """Bounded URL pHash cache with per-URL stampede protection."""

    def __init__(
        self,
        *,
        image_workers: ImageWorkers,
        provider_registry: ProviderRegistry,
        image_clients: ProxyClientManager,
        maxsize: int = 4096,
        app_config: Settings,
    ) -> None:
        self._app_config = app_config
        self._image_workers = image_workers
        self._provider_registry = provider_registry
        self._image_clients = image_clients
        self._hashes: AsyncMemoizer[str] = AsyncMemoizer(maxsize=maxsize)

    async def close(self) -> None:
        """Release shared image hash computations."""
        await self._hashes.close()

    async def fetch(self, url: str) -> FetchedImage:
        """Fetch an artwork image for comparison; see :func:`fetch_art`."""
        return await fetch_art(
            url,
            provider_registry=self._provider_registry,
            image_clients=self._image_clients,
            app_config=self._app_config,
        )

    async def cached_url_phash(self, url: str, *, fresh: bool = False) -> str | None:
        """Return the pHash for *url*, computing and caching when needed."""

        async def compute() -> str:
            return await self._image_workers.compute_from_bytes(
                (await self.fetch(url)).data
            )

        try:
            return (
                await compute()
                if fresh
                else await self._hashes.get_or_compute(url, compute)
            )
        except EXPECTED_ERRORS as exc:
            logger.debug("Could not fingerprint a remote image: %s", exc)
            return None
