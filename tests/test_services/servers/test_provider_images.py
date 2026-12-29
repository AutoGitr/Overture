"""Images fetched from media servers and artwork hosts."""

lazy import httpx2
lazy import pytest

lazy from overture.config import Settings
lazy from overture.domain import MediaServerState
lazy from overture.media_servers.registry import ProviderRegistry
lazy from overture.services.served import Keep
lazy from overture.services.servers.images import RemoteImages
lazy from overture.utils import image_fetch
lazy from overture.utils.errors import NotFoundError
lazy from overture.utils.image_fetch import (
    ImageHostUnreachableError,
    RateLimitedError,
    RemoteImageError,
)
lazy from tests.helpers.factories import png_header
lazy from tests.helpers.http_mock import MockHandler, RecordingMockTransport
lazy from tests.helpers.media_servers import (
    TEST_SERVER_ID,
    attached_registry,
    configure,
)
lazy from tests.helpers.runtime_helpers import StaticImages

SERVER_IMAGE = "http://127.0.0.1:32400/thumb"
PUBLIC_IMAGE = "https://images.test/poster.png"
PNG = png_header(20, 30)


def _png(_request: httpx2.Request) -> httpx2.Response:
    return httpx2.Response(200, content=PNG, headers={"Content-Type": "image/png"})


@pytest.fixture
def registry(app_config: Settings) -> ProviderRegistry:
    configure(app_config, url="http://127.0.0.1:32400", api_key="server-token")
    return attached_registry(app_config)


def _images(
    registry: ProviderRegistry, handler: MockHandler
) -> tuple[RemoteImages, RecordingMockTransport]:
    transport = RecordingMockTransport(handler)
    client = httpx2.AsyncClient(transport=transport)
    return StaticImages(client, registry), transport


async def test_only_the_media_server_may_be_private_and_is_sent_its_credentials(
    registry: ProviderRegistry,
) -> None:
    images, transport = _images(registry, _png)

    for url in (SERVER_IMAGE, PUBLIC_IMAGE):
        assert (await images.fetch(url)).data == PNG
        assert await images.size(url) == (20, 30)
    for fetch in (images.fetch, images.size):
        with pytest.raises(RemoteImageError, match="Private image URLs"):
            await fetch("http://127.0.0.1:9000/thumb")

    assert [
        (request.url.host, request.headers.get("X-Plex-Token"))
        for request in transport.requests
    ] == [("127.0.0.1", "server-token")] * 2 + [("images.test", None)] * 2


async def test_only_a_server_set_to_goes_without_tls_verification(
    app_config: Settings,
) -> None:
    configure(app_config, url="https://media.test:32400", verify_tls=False)
    images = RemoteImages(attached_registry(app_config))

    unverified = images.client("https://media.test:32400/thumb")
    verified = images.client(PUBLIC_IMAGE)

    assert unverified is not verified
    assert images.client("https://other.test/a.jpg") is verified
    assert not verified.follow_redirects
    await images.close()
    assert unverified.is_closed
    assert verified.is_closed


@pytest.mark.usefixtures("pause_clock")
async def test_a_paused_host_is_refused_at_once_unless_the_caller_waits(
    registry: ProviderRegistry,
) -> None:
    limits = iter([httpx2.Response(429, headers={"Retry-After": "0"})])
    images, transport = _images(
        registry, lambda request: next(limits, None) or _png(request)
    )

    assert (await images.fetch(PUBLIC_IMAGE, wait=True)).data == PNG
    assert transport.call_count == 2

    image_fetch.IMAGE_HOST_PAUSES.limited("images.test")
    for fetch in (images.fetch, images.size, images.proxy):
        with pytest.raises(RateLimitedError, match="is rate limiting requests"):
            await fetch(PUBLIC_IMAGE)
    assert transport.call_count == 2


async def test_a_server_that_is_down_says_so_in_its_own_words(
    registry: ProviderRegistry,
) -> None:
    def refused(_request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("Connection refused")

    images, _ = _images(registry, refused)
    with pytest.raises(ImageHostUnreachableError, match="Could not reach 127"):
        await images.fetch(SERVER_IMAGE)

    health = registry.get(TEST_SERVER_ID).health
    health.record(MediaServerState.UNREACHABLE, "Plex is switched off")
    with pytest.raises(ImageHostUnreachableError, match="Plex is switched off"):
        await images.fetch(SERVER_IMAGE)


async def test_a_server_image_is_shown_and_kept_for_a_week(
    registry: ProviderRegistry,
) -> None:
    images, _ = _images(registry, _png)

    shown = await images.proxy(SERVER_IMAGE)

    assert (shown.content, shown.media_type, shown.keep) == (
        PNG,
        "image/png",
        Keep.A_WEEK,
    )


@pytest.mark.parametrize(
    ("status", "error"), [(500, RemoteImageError), (404, NotFoundError)]
)
async def test_an_image_the_server_lacks_is_no_failure_of_the_server(
    registry: ProviderRegistry, status: int, error: type[Exception]
) -> None:
    images, _ = _images(registry, lambda _request: httpx2.Response(status))

    with pytest.raises(error):
        await images.proxy(SERVER_IMAGE)
