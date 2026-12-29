"""Images fetched from media servers and artwork hosts.

The one home of whether a host is trusted: only a configured media server's own
URLs may resolve to a private address, skip TLS verification when it is set to,
and carry its credentials.
"""

lazy import asyncio
lazy from functools import partial

lazy import httpx2

lazy from overture.integrations.http import create_client, retrying
lazy from overture.media_servers.registry import ProviderRegistry
lazy from overture.services.served import Keep, ServedBytes
lazy from overture.utils.errors import NotFoundError
lazy from overture.utils.image_fetch import (
    RATE_LIMIT_RETRIES,
    SHARED_IMAGE_TRANSFERS,
    FetchedImage,
    ImageHostUnreachableError,
    ImageNotFoundError,
    fetch_image,
    raise_if_rate_limited,
    sniff_image_size,
)
lazy from overture.utils.progress import BytesProgress

_IMAGE_RETRY_DELAYS = (0.2, 0.5)


class RemoteImages:
    """Fetch images over clients every caller shares."""

    def __init__(self, provider_registry: ProviderRegistry) -> None:
        self._provider_registry = provider_registry
        limits = httpx2.Limits(max_connections=100, max_keepalive_connections=50)
        self._clients = {
            verify: create_client(verify=verify, follow_redirects=False, limits=limits)
            for verify in (True, False)
        }

    def client(self, url: str) -> httpx2.AsyncClient:
        """Return the client whose TLS policy fits *url*."""
        provider = self._provider_registry.for_url(url)
        return self._clients[provider is None or provider.server.verify_tls_for(url)]

    async def fetch(
        self,
        url: str,
        *,
        wait: bool = False,
        any_format: bool = False,
        on_progress: BytesProgress | None = None,
        transfer_slots: asyncio.Semaphore | None = SHARED_IMAGE_TRANSFERS,
    ) -> FetchedImage:
        """Fetch the image at *url*.

        Background work waits out a host's rate limit with *wait*; without it a
        paused host is refused at once. With *any_format* an image that is only
        shown or compared may be other than JPEG or PNG. *transfer_slots* are
        those of :func:`~overture.utils.image_fetch.fetch_image`.

        Raises:
            RateLimitedError: When the host rate-limits Overture.
            ImageHostUnreachableError: When the host does not answer.
            RemoteImageError: When it answers anything but an image taken.
        """
        if not wait:
            raise_if_rate_limited(url)
        server = self._provider_registry.for_url(url)
        try:
            return await fetch_image(
                url,
                self.client(url),
                allow_generic_image=any_format,
                allow_private=server is not None,
                headers=self._provider_registry.download_headers(url),
                on_progress=on_progress,
                transfer_slots=transfer_slots,
                rate_limit_retries=RATE_LIMIT_RETRIES if wait else 0,
            )
        except ImageHostUnreachableError as exc:
            if server is not None and server.health.current.down:
                raise ImageHostUnreachableError(server.health.current.message) from exc
            raise

    async def size(self, url: str) -> tuple[int, int]:
        """Return the width and height of the image at *url*, for someone waiting.

        Raises:
            RateLimitedError: When the host rate-limits Overture.
            ImageHostUnreachableError: When the host does not answer.
            RemoteImageError: When it answers anything but an image taken.
        """
        raise_if_rate_limited(url)
        return await sniff_image_size(
            url,
            self.client(url),
            allow_private=self._provider_registry.for_url(url) is not None,
            headers=self._provider_registry.download_headers(url),
        )

    async def proxy(self, url: str) -> ServedBytes:
        """Return a media server's image to show in the browser.

        Raises:
            NotFoundError: When the server shows no such image.
            RemoteImageError: When it cannot be fetched.
        """
        try:
            image = await retrying(
                partial(self.fetch, url, any_format=True),
                label="provider image fetch",
                transient=(ImageHostUnreachableError,),
                # Short: a sidebar full of thumbnails must not stall on one blip.
                retry_delays=_IMAGE_RETRY_DELAYS,
            )
        except ImageNotFoundError as exc:
            raise NotFoundError("The media server shows no such image") from exc
        return ServedBytes(image.data, image.media_type, Keep.A_WEEK)

    async def close(self) -> None:
        """Close the clients."""
        for client in self._clients.values():
            await client.aclose()
