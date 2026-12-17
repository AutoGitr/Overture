"""Coverage for the bounded media-server image proxy."""

lazy from typing import Any, Never, cast

lazy import httpx2
lazy import pytest

lazy from overture.media_servers.adapters import ProviderImageRequest
lazy from overture.services.served import Keep
lazy from overture.services.servers import images as module
lazy from overture.utils import image_fetch
lazy from overture.utils.errors import NotFoundError, OvertureError, UnavailableError
lazy from overture.utils.image_fetch import (
    FetchedImage,
    ImageNotFoundError,
    RemoteImageError,
)


class FakeProxyClients:
    def __init__(self, client: Any) -> None:
        self._client = client
        self.requested_urls: list[str] = []

    async def get_client(self, url: str | None = None) -> Any:
        self.requested_urls.append(url or "")
        return self._client


async def test_proxy_provider_image_fetches_with_resolved_client_and_auth(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = httpx2.AsyncClient()
    proxy_clients = FakeProxyClients(client)
    request = ProviderImageRequest(
        url="https://plex.example/img",
        headers={"X-Plex-Token": "secret"},
        params={"width": "300"},
    )
    captured: dict[str, Any] = {}

    async def fake_fetch_image(
        url: str, passed_client: httpx2.AsyncClient, **kwargs: Any
    ) -> FetchedImage:
        captured.update(url=url, client=passed_client, **kwargs)
        return FetchedImage(data=b"pixel-data", media_type="image/png")

    monkeypatch.setattr(module, "fetch_image", fake_fetch_image)

    response = await module.proxy_provider_image(
        request, proxy_clients=cast("Any", proxy_clients)
    )

    assert response.content == b"pixel-data"
    assert response.media_type == "image/png"
    assert response.keep is Keep.A_WEEK
    assert proxy_clients.requested_urls == ["https://plex.example/img"]
    assert captured["client"] is client
    assert captured["url"] == "https://plex.example/img"
    assert captured["headers"] == {"X-Plex-Token": "secret"}
    assert captured["params"] == {"width": "300"}
    assert captured["allow_private"] is True


@pytest.mark.parametrize(
    ("error", "kind"),
    [
        (RemoteImageError("plex.example returned HTTP 500"), RemoteImageError),
        # The server shows no such image, which is no failure of the server.
        (ImageNotFoundError("plex.example returned HTTP 404"), NotFoundError),
    ],
)
async def test_proxy_provider_image_answers_for_what_the_server_answered(
    monkeypatch: pytest.MonkeyPatch, error: RemoteImageError, kind: type[OvertureError]
) -> None:
    async def fake_fetch_image(*_args: object, **_kwargs: object) -> Never:
        raise error

    monkeypatch.setattr(module, "fetch_image", fake_fetch_image)

    with pytest.raises(kind):
        await module.proxy_provider_image(
            ProviderImageRequest(url="https://plex.example/img", headers={}),
            proxy_clients=cast("Any", FakeProxyClients(httpx2.AsyncClient())),
        )


async def test_proxy_provider_image_refuses_a_paused_host_at_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_fetch_image(*_args: object, **_kwargs: object) -> Never:
        raise AssertionError("a paused host is not asked")

    monkeypatch.setattr(module, "fetch_image", fake_fetch_image)
    image_fetch.IMAGE_HOST_PAUSES.limited("plex.example")

    with pytest.raises(UnavailableError) as exc_info:
        await module.proxy_provider_image(
            ProviderImageRequest(url="https://plex.example/img", headers={}),
            proxy_clients=cast("Any", FakeProxyClients(httpx2.AsyncClient())),
        )

    assert "plex.example is rate limiting requests" in str(exc_info.value)


async def test_a_provider_image_that_times_out_is_unreachable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def slow(*_args: Any, **_kwargs: Any) -> Never:
        raise httpx2.ReadTimeout("too slow")

    monkeypatch.setattr(module, "fetch_image", slow)
    with pytest.raises(UnavailableError, match="temporarily unreachable"):
        await module.proxy_provider_image(
            ProviderImageRequest(url="https://plex.example/img", headers={}),
            proxy_clients=cast("Any", FakeProxyClients(None)),
        )
