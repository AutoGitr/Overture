"""HTTP client retry and timeout contracts."""

lazy import asyncio

lazy import httpx2
lazy import pytest

lazy import overture.integrations.http as http_module
lazy from overture.config import Settings
lazy from overture.domain import MediaType
lazy from overture.integrations.http import (
    RequestLimiter,
    create_client,
    request_with_retry,
    retrying,
)
lazy from overture.integrations.proxy import ProxyClientManager
lazy from overture.integrations.tmdb import TMDBClient
lazy from overture.media_servers.http_client import server_answer
lazy from overture.media_servers.plex.client import PlexClient
lazy from overture.utils.cache import TimedRegistry
lazy from tests.helpers.http_mock import RecordingMockTransport
lazy from tests.helpers.media_servers import server_of


async def test_create_client_applies_standard_timeout() -> None:
    client = create_client()
    try:
        assert client.timeout.connect == pytest.approx(10.0)
        assert client.timeout.read == pytest.approx(30.0)
        assert client.timeout.write == pytest.approx(30.0)
        assert client.timeout.pool == pytest.approx(30.0)
    finally:
        await client.aclose()


async def test_http_client_owners_reject_reuse_after_close(
    app_config: Settings,
) -> None:
    tmdb = TMDBClient(app_config=app_config)
    proxy = ProxyClientManager(app_config=app_config)
    plex = PlexClient(server=server_of(app_config), app_config=app_config)
    await tmdb.close()
    await proxy.close()
    await plex.close()
    with pytest.raises(RuntimeError, match="closed"):
        await tmdb.get_details(MediaType.MOVIE, 1)
    with pytest.raises(RuntimeError, match="closed"):
        await proxy.get_client()
    with pytest.raises(RuntimeError, match="closed"):
        await plex.get_client()


async def test_request_with_retry_retries_transient_5xx() -> None:
    def handler(_: httpx2.Request) -> httpx2.Response:
        if transport.call_count == 1:
            return httpx2.Response(503)
        return httpx2.Response(200, json={"ok": True})

    transport = RecordingMockTransport(handler)
    async with httpx2.AsyncClient(transport=transport) as client:
        response = await request_with_retry(
            client,
            "GET",
            "https://upstream.test/resource",
            retry_delays=(0,),
        )

    assert response.status_code == 200
    assert response.json() == {"ok": True}
    assert transport.call_count == 2


async def test_request_with_retry_does_not_retry_terminal_4xx() -> None:
    transport = RecordingMockTransport(
        lambda _: httpx2.Response(404, json={"detail": "missing"})
    )
    async with httpx2.AsyncClient(transport=transport) as client:
        response = await request_with_retry(
            client,
            "GET",
            "https://upstream.test/missing",
            retry_delays=(0,),
        )

    assert response.status_code == 404
    assert transport.call_count == 1


async def test_request_with_retry_raises_last_transient_exception() -> None:
    def handler(_: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectTimeout("api_key=super-secret")

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(handler)) as client:
        with pytest.raises(httpx2.ConnectTimeout):
            await request_with_retry(
                client,
                "GET",
                "https://upstream.test/timeout",
                retry_delays=(0,),
            )


def test_host_rate_limit_tracking_stays_bounded() -> None:
    """Per-host pacing must not grow without limit across arbitrary URLs."""
    registry: TimedRegistry[str, float] = TimedRegistry(
        maxsize=1000,
        ttl_seconds=300.0,
    )

    for index in range(1000 * 2):
        registry.set(f"host-{index}.example.test", float(index), float(index))

    assert len(registry) <= 1000


def test_idle_hosts_are_forgotten_once_past_the_window() -> None:
    registry: TimedRegistry[str, float] = TimedRegistry(maxsize=10, ttl_seconds=300.0)
    registry.set("stale.example.test", 1.0, now=0.0)

    assert registry.get("stale.example.test", now=100.0) == pytest.approx(1.0)
    assert registry.get("stale.example.test", now=1_000.0) is None


def test_a_servers_answer_is_kept_short_readable_and_without_its_key() -> None:
    def answer(body: str, content_type: str = "text/plain") -> str:
        response = httpx2.Response(
            500, text=body, headers={"Content-Type": content_type}
        )
        return server_answer(response, secrets=("sekret-key-1",))

    assert (
        answer(
            '{"title": "Error", "detail": "Access to the path denied"}',
            "application/json",
        )
        == "Access to the path denied"
    )
    assert answer('{"Message": "Index out of range"}', "application/json") == (
        "Index out of range"
    )
    assert answer("<html><head><title>Not Found</title></head></html>") == ""
    assert answer("denied for sekret-key-1") == "denied for [REDACTED]"
    assert len(answer("x " * 500)) == 200


async def test_requests_to_one_host_are_spaced_apart() -> None:
    now = 10.0
    waits: list[float] = []

    async def sleep(seconds: float) -> None:
        nonlocal now
        waits.append(seconds)
        now += seconds

    limiter = RequestLimiter(min_interval=0.5, clock=lambda: now, sleep=sleep)
    for url in ("https://a.test/1", "https://a.test/2", "https://b.test/1", "/local"):
        await limiter.wait(url)

    assert waits == [0.5]


async def test_retries_end_with_the_time_they_have_in_all(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def failing() -> None:
        raise httpx2.ConnectTimeout("timed out")

    async def hanging() -> None:
        await asyncio.Event().wait()

    with pytest.raises(httpx2.ReadTimeout, match="deadline exceeded"):
        await retrying(failing, label="test", retry_delays=(3600,))
    monkeypatch.setattr(http_module, "_RETRY_BUDGET_SECONDS", 0.01)
    with pytest.raises(httpx2.ReadTimeout, match="deadline exceeded"):
        await retrying(hanging, label="test", retry_delays=(0,))
