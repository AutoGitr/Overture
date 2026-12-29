"""Fetching remote artwork for comparison, and a bounded cache of its pHashes.

Matching fetches the same candidate images again and again, so each URL's
pHash is cached with per-URL stampede protection: concurrent match jobs do not
re-fetch and re-hash the same image.
"""

lazy import logging

lazy from overture.services.image_workers import ImageWorkers
lazy from overture.services.servers.images import RemoteImages
lazy from overture.utils.cache import AsyncMemoizer
lazy from overture.utils.failures import EXPECTED_ERRORS
lazy from overture.utils.image_fetch import FetchedImage
lazy from overture.utils.waiting import someone_waits

logger = logging.getLogger(__name__)


class ArtMatcherCache:
    """Bounded URL pHash cache with per-URL stampede protection."""

    def __init__(
        self,
        *,
        image_workers: ImageWorkers,
        images: RemoteImages,
        maxsize: int = 4096,
    ) -> None:
        self._image_workers = image_workers
        self._images = images
        self._hashes: AsyncMemoizer[str] = AsyncMemoizer(maxsize=maxsize)

    async def close(self) -> None:
        """Release shared image hash computations."""
        await self._hashes.close()

    async def fetch(self, url: str) -> FetchedImage:
        """Fetch an artwork image for comparison.

        A run waits out a rate limit, so that it misses no match.
        """
        return await self._images.fetch(
            url,
            wait=not someone_waits(),
            # Mediux makes its smaller renditions in AVIF only.
            any_format=True,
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
