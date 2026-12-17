"""Remote image fetch and sniffing safety tests."""

lazy import asyncio
lazy import base64
lazy import io
lazy import threading
lazy from collections.abc import AsyncIterator, Iterator
lazy from http.server import BaseHTTPRequestHandler, HTTPServer
lazy from io import BytesIO
lazy from typing import Any, override

lazy import httpx2
lazy import pytest
lazy from PIL import Image

lazy import overture.utils.image_fetch as image_mod
lazy from overture.utils import rate_limit
lazy from overture.utils.image_fetch import (
    MAX_IMAGE_BYTES,
    FetchedImage,
    ImageHostUnreachableError,
    ImageNotFoundError,
    RateLimitedError,
    RemoteImageError,
    fetch_image,
    is_supported_remote_image_type,
    normalise_content_type,
    raise_if_rate_limited,
    sniff_image_size,
)
lazy from tests.helpers.factories import png_header
lazy from tests.helpers.pause_clock import PauseClock
lazy from tests.helpers.waits import HANG_GUARD

PNG_DATA = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk"
    "YAAAAAYAAjCB0C8AAAAASUVORK5CYII="
)


@pytest.fixture(autouse=True)
def resolve_test_hosts_as_public(monkeypatch: pytest.MonkeyPatch) -> None:
    """Avoid DNS dependence while preserving explicit private-host test overrides."""

    async def public_url(_: str) -> bool:
        return False

    monkeypatch.setattr(image_mod, "is_private_url", public_url)


class _PngHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        self.send_response(200)
        self.send_header("content-type", "image/png")
        self.send_header("content-length", str(len(PNG_DATA)))
        self.end_headers()
        self.wfile.write(PNG_DATA)

    @override
    def log_message(self, format: str, *args: Any) -> None:
        return


@pytest.fixture
def loopback_png() -> Iterator[int]:
    """A PNG served on this machine, at the port this yields."""
    server = HTTPServer(("127.0.0.1", 0), _PngHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server.server_port
    server.shutdown()
    server.server_close()


async def test_an_image_whose_connection_reaches_this_machine_is_refused(
    monkeypatch: pytest.MonkeyPatch, loopback_png: int
) -> None:
    # The checked lookup calls the host public; the connection reaches loopback.
    monkeypatch.setattr(image_mod, "getproxies", dict, raising=False)
    url = f"http://127.0.0.1:{loopback_png}/one.png"
    async with httpx2.AsyncClient() as client:
        with pytest.raises(RemoteImageError, match="Private image URLs"):
            await fetch_image(url, client)
        # A trusted media server's own private address is still fetched.
        fetched = await fetch_image(url, client, allow_private=True)
    assert fetched.data == PNG_DATA


def test_content_type_and_tmdb_preview_helpers() -> None:
    assert normalise_content_type("Image/JPEG; charset=binary") == "image/jpeg"
    assert is_supported_remote_image_type("image/png") is True
    assert is_supported_remote_image_type("image/webp") is False
    assert (
        is_supported_remote_image_type("image/webp", allow_generic_image=True) is True
    )


@pytest.mark.parametrize(
    ("failure", "kind"),
    [
        (httpx2.ConnectError("refused"), ImageHostUnreachableError),
        (httpx2.RemoteProtocolError("cut off"), ImageHostUnreachableError),
    ],
)
async def test_a_host_that_does_not_answer_is_named(
    failure: Exception, kind: type[RemoteImageError]
) -> None:
    def handler(_request: httpx2.Request) -> httpx2.Response:
        raise failure

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(handler)) as client:
        with pytest.raises(kind, match=r"images\.test") as raised:
            await fetch_image("https://images.test/a.png", client)
    assert raised.value.__cause__ is failure


async def test_fetch_image_rejects_unsupported_content_type() -> None:
    def handler(_: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            200,
            headers={"content-type": "text/html"},
            content=b"<html></html>",
        )

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(handler)) as client:
        with pytest.raises(RemoteImageError, match="text/html instead of a JPG or PNG"):
            await fetch_image("https://images.test/poster.jpg", client)


async def test_fetch_image_enforces_content_length_limit() -> None:
    def handler(_: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            200,
            headers={
                "content-type": "image/jpeg",
                "content-length": str(MAX_IMAGE_BYTES + 1),
            },
            content=b"",
        )

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(handler)) as client:
        with pytest.raises(RemoteImageError, match="exceeds"):
            await fetch_image("https://images.test/huge.jpg", client)


async def test_fetch_image_allows_valid_png() -> None:

    def handler(_: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            200,
            headers={"content-type": "image/png"},
            content=PNG_DATA,
        )

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(handler)) as client:
        assert (
            await fetch_image("https://images.test/one.png", client)
        ).data == PNG_DATA


def _webp() -> bytes:
    buffer = BytesIO()
    Image.new("RGB", (4, 4)).save(buffer, format="WEBP")
    return buffer.getvalue()


async def test_fetch_image_names_any_decodable_format_only_when_asked() -> None:
    webp = _webp()

    def handler(_: httpx2.Request) -> httpx2.Response:
        # Mislabelled: the media type is read from the bytes, not the header.
        return httpx2.Response(
            200, headers={"content-type": "image/jpeg"}, content=webp
        )

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(handler)) as client:
        image = await fetch_image(
            "https://images.test/one.webp", client, allow_generic_image=True
        )
        assert image == FetchedImage(data=webp, media_type="image/webp")

        # Saved images stay JPEG or PNG, and the refusal names what was served.
        with pytest.raises(RemoteImageError, match="Unsupported image format: WEBP"):
            await fetch_image(
                "https://images.test/one.webp",
                client,
                allow_generic_image=False,
            )


async def test_fetch_image_refuses_undecodable_bytes_even_when_generic() -> None:
    def handler(_: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            200, headers={"content-type": "image/svg+xml"}, content=b"<svg/>"
        )

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(handler)) as client:
        with pytest.raises(RemoteImageError, match="Unreadable image bytes"):
            await fetch_image(
                "https://images.test/one.svg", client, allow_generic_image=True
            )


async def test_fetch_image_reports_the_bytes_it_receives() -> None:
    reports: list[tuple[int, int | None]] = []

    async def on_progress(received: int, total: int | None) -> None:
        reports.append((received, total))

    def handler(_: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            200,
            headers={"content-type": "image/png"},
            content=PNG_DATA,
        )

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(handler)) as client:
        await fetch_image(
            "https://images.test/one.png",
            client,
            on_progress=on_progress,
        )

    assert reports == [(len(PNG_DATA), len(PNG_DATA))]


async def test_fetch_image_strips_credentials_on_cross_origin_redirect() -> None:

    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.host == "images.test":
            assert request.headers["x-api-key"] == "secret"
            assert request.url.params["credential"] == "secret"
            return httpx2.Response(
                302,
                headers={"location": "https://cdn.test/one.png"},
                request=request,
            )
        assert request.url.host == "cdn.test"
        assert "x-api-key" not in request.headers
        assert "credential" not in request.url.params
        return httpx2.Response(
            200,
            headers={"content-type": "image/png"},
            content=PNG_DATA,
            request=request,
        )

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(handler)) as client:
        result = (
            await fetch_image(
                "https://images.test/one.png",
                client,
                headers={"X-Api-Key": "secret"},
                params={"credential": "secret"},
            )
        ).data

    assert result == PNG_DATA


@pytest.mark.parametrize("sniff", [False, True])
async def test_image_request_rejects_untrusted_private_redirect(
    monkeypatch: pytest.MonkeyPatch,
    sniff: bool,
) -> None:
    async def private_url(url: str) -> bool:
        return "private.test" in url

    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.host == "images.test":
            return httpx2.Response(
                302,
                headers={"location": "http://private.test/one.png"},
                request=request,
            )
        raise AssertionError("private redirect should be rejected before dispatch")

    monkeypatch.setattr(image_mod, "is_private_url", private_url)
    async with httpx2.AsyncClient(
        transport=httpx2.MockTransport(handler),
        follow_redirects=True,
    ) as client:
        request = sniff_image_size if sniff else fetch_image
        with pytest.raises(RemoteImageError, match="Unsafe image redirect"):
            await request("https://images.test/one.png", client, allow_private=True)


async def test_sniff_image_size_rejects_a_private_initial_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def private_url(_: str) -> bool:
        return True

    def handler(_: httpx2.Request) -> httpx2.Response:
        raise AssertionError("private URL should be rejected before request dispatch")

    monkeypatch.setattr(image_mod, "is_private_url", private_url)
    async with httpx2.AsyncClient(transport=httpx2.MockTransport(handler)) as client:
        with pytest.raises(RemoteImageError, match="Private image URLs"):
            await sniff_image_size("http://127.0.0.1/poster.jpg", client)


async def test_an_image_is_measured_behind_a_megabyte_of_metadata() -> None:
    encoded = io.BytesIO()
    Image.new("RGB", (1000, 1500)).save(encoded, format="JPEG")
    jpeg = encoded.getvalue()
    # Photoshop writes its history as APP1 segments, ahead of the size.
    segment = b"\xff\xe1" + (65_535).to_bytes(2) + bytes(65_533)
    padded = jpeg[:2] + segment * 16 + jpeg[2:]

    def handler(_: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            200, headers={"content-type": "image/jpeg"}, content=padded
        )

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(handler)) as client:
        size = await sniff_image_size("https://images.test/one.jpg", client)
    assert size == (1000, 1500)


async def test_sniff_strips_cross_origin_credentials_and_closes_response() -> None:
    responses: list[httpx2.Response] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.host == "images.test":
            assert request.headers["x-api-key"] == "secret"
            response = httpx2.Response(
                302,
                headers={"location": "https://cdn.test/one.png"},
            )
        else:
            assert "x-api-key" not in request.headers
            response = httpx2.Response(
                200,
                headers={"content-type": "image/png"},
                content=PNG_DATA,
            )
        responses.append(response)
        return response

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(handler)) as client:
        assert await sniff_image_size(
            "https://images.test/one.png",
            client,
            headers={"X-Api-Key": "secret"},
        ) == (1, 1)

    assert len(responses) == 2
    assert all(response.is_closed for response in responses)


@pytest.mark.parametrize("sniff", [False, True])
async def test_image_request_bounds_redirect_loops(
    monkeypatch: pytest.MonkeyPatch,
    sniff: bool,
) -> None:
    requests: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        requests.append(request)
        return httpx2.Response(302, headers={"location": "/again.png"})

    monkeypatch.setattr(image_mod, "MAX_IMAGE_REDIRECTS", 2)
    async with httpx2.AsyncClient(transport=httpx2.MockTransport(handler)) as client:
        request = sniff_image_size if sniff else fetch_image
        with pytest.raises(RemoteImageError, match="Too many image redirects"):
            await request("https://images.test/one.png", client)

    assert len(requests) == 3


@pytest.mark.parametrize("length", ["-1", "invalid"])
async def test_fetch_rejects_invalid_content_length(length: str) -> None:
    def handler(_: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            200,
            headers={"content-type": "image/png", "content-length": length},
            content=PNG_DATA,
        )

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(handler)) as client:
        with pytest.raises(RemoteImageError, match="Invalid Content-Length"):
            await fetch_image("https://images.test/one.png", client)


async def test_fetch_enforces_limit_on_received_bytes() -> None:
    def handler(_: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            200,
            headers={"content-type": "image/png", "content-length": "1"},
            content=PNG_DATA,
        )

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(handler)) as client:
        with pytest.raises(RemoteImageError, match="exceeds"):
            await fetch_image("https://images.test/one.png", client, max_bytes=10)


async def test_a_transfer_without_slots_does_not_wait_for_shared_transfers() -> None:
    """Art downloads are bounded by their lane, never by bulk comparisons."""

    def handler(_: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            200, headers={"content-type": "image/png"}, content=PNG_DATA
        )

    slots = asyncio.Semaphore(1)
    await slots.acquire()
    async with httpx2.AsyncClient(transport=httpx2.MockTransport(handler)) as client:
        fetched = await asyncio.wait_for(
            fetch_image("https://images.test/poster.png", client, transfer_slots=None),
            timeout=HANG_GUARD,
        )
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(
                fetch_image(
                    "https://images.test/poster.png", client, transfer_slots=slots
                ),
                timeout=0.05,
            )

    assert fetched.data == PNG_DATA


def _host_handler(
    responses: dict[str, list[httpx2.Response]],
) -> httpx2.MockTransport:
    """Answer each host with its queued responses, then with a PNG."""

    def handler(request: httpx2.Request) -> httpx2.Response:
        queued = responses.get(request.url.host, [])
        if queued:
            return queued.pop(0)
        return httpx2.Response(
            200, headers={"content-type": "image/png"}, content=PNG_DATA
        )

    return httpx2.MockTransport(handler)


async def test_a_rate_limited_host_pauses_only_its_own_later_fetches(
    pause_clock: PauseClock,
) -> None:
    transport = _host_handler(
        {"tpdb.test": [httpx2.Response(429, headers={"Retry-After": "120"})]}
    )
    async with httpx2.AsyncClient(transport=transport) as client:
        with pytest.raises(
            RateLimitedError,
            match=r"tpdb\.test is rate limiting requests; pausing them for 120s",
        ):
            await fetch_image("https://tpdb.test/poster.png", client)
        assert (await fetch_image("https://other.test/a.png", client)).data == PNG_DATA
        assert pause_clock.waits == []

        with pytest.raises(RateLimitedError, match=r"tpdb\.test .*try again in 120s"):
            raise_if_rate_limited("https://tpdb.test/poster.png")
        with pytest.raises(RateLimitedError, match=r"tpdb\.test .*try again in 120s"):
            raise_if_rate_limited()
        raise_if_rate_limited("https://other.test/a.png")

        assert (await fetch_image("https://tpdb.test/p.png", client)).data == PNG_DATA
    assert pause_clock.waits == [120]
    raise_if_rate_limited()


@pytest.mark.usefixtures("pause_clock")
async def test_a_failed_status_names_the_host_without_pausing_it() -> None:
    transport = _host_handler({"tpdb.test": [httpx2.Response(404)]})
    async with httpx2.AsyncClient(transport=transport) as client:
        with pytest.raises(
            RemoteImageError, match=r"tpdb\.test returned HTTP 404"
        ) as exc:
            await fetch_image("https://tpdb.test/poster.png", client)
    assert not isinstance(exc.value, RateLimitedError)
    # The host holds no image there, which callers tell from a failure.
    assert isinstance(exc.value, ImageNotFoundError)
    raise_if_rate_limited()


@pytest.mark.usefixtures("pause_clock")
async def test_measuring_says_what_the_host_answered() -> None:
    page = httpx2.Response(200, headers={"content-type": "text/html"}, content=b"<p>")
    cut = httpx2.Response(
        200, headers={"content-type": "image/png"}, content=b"\x89PNG"
    )
    transport = _host_handler(
        {"tpdb.test": [httpx2.Response(404), page, cut, httpx2.Response(429)]}
    )
    async with httpx2.AsyncClient(transport=transport) as client:
        for reason in (
            "returned HTTP 404",
            "returned text/html",
            "no image whose size",
        ):
            with pytest.raises(RemoteImageError, match=reason):
                await sniff_image_size("https://tpdb.test/p.png", client)
        with pytest.raises(RateLimitedError, match="pausing them for 60s"):
            await sniff_image_size("https://tpdb.test/p.png", client)


async def test_a_fetch_waiting_out_a_pause_holds_no_transfer_slot(
    monkeypatch: pytest.MonkeyPatch, pause_clock: PauseClock
) -> None:
    waiting = asyncio.Event()
    release = asyncio.Event()

    async def sleep(delay: float) -> None:
        waiting.set()
        await release.wait()
        await pause_clock.sleep(delay)

    monkeypatch.setattr(rate_limit, "sleep", sleep)
    image_mod.IMAGE_HOST_PAUSES.limited("tpdb.test")
    slots = asyncio.Semaphore(1)
    async with httpx2.AsyncClient(transport=_host_handler({})) as client:
        paused = asyncio.create_task(
            fetch_image("https://tpdb.test/p.png", client, transfer_slots=slots)
        )
        await waiting.wait()
        other = fetch_image("https://other.test/a.png", client, transfer_slots=slots)
        assert (await asyncio.wait_for(other, timeout=HANG_GUARD)).data == PNG_DATA
        release.set()
        assert (await paused).data == PNG_DATA


@pytest.mark.parametrize("content_type", [None, "application/octet-stream"])
async def test_an_untyped_response_is_judged_by_its_bytes(
    content_type: str | None,
) -> None:
    png = BytesIO()
    Image.new("RGB", (2, 3)).save(png, format="PNG")

    def handler(_: httpx2.Request) -> httpx2.Response:
        headers = {} if content_type is None else {"content-type": content_type}
        return httpx2.Response(200, headers=headers, content=png.getvalue())

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(handler)) as client:
        fetched = await fetch_image("https://example.test/poster", client)

    assert fetched.media_type == "image/png"


async def test_background_fetches_wait_out_rate_limits_then_ask_again(
    pause_clock: PauseClock,
) -> None:
    limited = [httpx2.Response(429, headers={"Retry-After": "30"}) for _ in range(3)]
    transport = _host_handler({"tpdb.test": limited})
    async with httpx2.AsyncClient(transport=transport) as client:
        with pytest.raises(RateLimitedError):
            await fetch_image("https://tpdb.test/p.png", client, rate_limit_retries=1)
        assert (
            await fetch_image("https://tpdb.test/p.png", client, rate_limit_retries=1)
        ).data == PNG_DATA
    # Each limit doubles the pause from the first minute.
    assert pause_clock.waits == [60, 120, 240]


async def test_behind_a_proxy_the_connections_address_is_not_the_hosts(
    monkeypatch: pytest.MonkeyPatch, loopback_png: int
) -> None:
    monkeypatch.setattr(image_mod, "getproxies", lambda: {"http": "http://proxy"})
    url = f"http://127.0.0.1:{loopback_png}/one.png"
    async with httpx2.AsyncClient() as client:
        assert (await fetch_image(url, client)).data == PNG_DATA


@pytest.mark.parametrize("location", [None, "https://[malformed/one.png"])
async def test_a_redirect_must_name_where_it_leads(location: str | None) -> None:
    headers = {} if location is None else {"location": location}

    def handler(_request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(302, headers=headers)

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(handler)) as client:
        with pytest.raises(RemoteImageError):
            await fetch_image("https://images.test/one.png", client)


async def test_a_malformed_port_is_no_image_link() -> None:
    async with httpx2.AsyncClient() as client:
        with pytest.raises(RemoteImageError):
            await fetch_image(
                "https://images.test:port/one.png", client, allow_private=True
            )


async def test_an_image_of_unstated_length_is_fetched() -> None:
    async def body() -> AsyncIterator[bytes]:
        yield PNG_DATA

    def handler(_request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            200, headers={"content-type": "image/png"}, content=body()
        )

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(handler)) as client:
        fetched = await fetch_image("https://images.test/one.png", client)
    assert fetched.data == PNG_DATA


@pytest.mark.parametrize(
    ("data", "message"),
    [
        (png_header(20_000, 20_000), "cannot be read"),
        (PNG_DATA[:12], "no image whose size can be read"),
    ],
)
async def test_sniffing_refuses_an_image_without_a_usable_size(
    monkeypatch: pytest.MonkeyPatch, data: bytes, message: str
) -> None:
    monkeypatch.setattr(image_mod, "MAX_SNIFF_BYTES", 12)

    def handler(_request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, headers={"content-type": "image/png"}, content=data)

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(handler)) as client:
        with pytest.raises(RemoteImageError, match=message):
            await sniff_image_size("https://images.test/one.png", client)
