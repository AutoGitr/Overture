"""Bounded media-server image proxy."""

lazy from functools import partial

lazy import httpx2

lazy from overture.integrations.http import retrying
lazy from overture.integrations.proxy import ProxyClientManager
lazy from overture.media_servers.adapters import ProviderImageRequest
lazy from overture.services.served import Keep, ServedBytes
lazy from overture.utils.errors import NotFoundError, UnavailableError
lazy from overture.utils.image_fetch import (
    ImageHostUnreachableError,
    ImageNotFoundError,
    fetch_image,
    raise_if_rate_limited,
)

_IMAGE_RETRY_DELAYS = (0.2, 0.5)


async def proxy_provider_image(
    request: ProviderImageRequest,
    *,
    proxy_clients: ProxyClientManager,
) -> ServedBytes:
    """Fetch and return one authenticated, bounded media-server image."""
    client = await proxy_clients.get_client(request.url)
    try:
        raise_if_rate_limited(request.url)
        image = await retrying(
            partial(
                fetch_image,
                request.url,
                client,
                allow_generic_image=True,
                allow_private=True,
                headers=request.headers,
                params=request.params,
            ),
            label="provider image fetch",
            transient=(ImageHostUnreachableError,),
            # Short: a sidebar full of thumbnails must not stall on one blip.
            retry_delays=_IMAGE_RETRY_DELAYS,
        )
    except ImageNotFoundError as exc:
        raise NotFoundError("The media server shows no such image") from exc
    except httpx2.ReadTimeout as exc:
        raise UnavailableError("Image temporarily unreachable") from exc
    return ServedBytes(image.data, image.media_type, Keep.A_WEEK)
