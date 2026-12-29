"""HTTP client retry and timeout contracts."""

lazy import asyncio

lazy import httpx2
lazy import pytest

lazy import overture.integrations.http as http_module
lazy from overture.config import Settings
lazy from overture.domain import MediaType
lazy from overture.integrations.http import (
    create_client,
    request_with_retry,
    retrying,
)
lazy from overture.integrations.tmdb import TMDBClient
lazy from overture.media_servers.connection import server_answer
lazy from tests.helpers.http_mock import RecordingMockTransport


async def test_create_client_applies_standard_timeout() -> None:
    client = create_client()
    try:
        assert client.timeout.connect == pytest.approx(10.0)
        assert client.timeout.read == pytest.approx(30.0)
        assert client.timeout.write == pytest.approx(30.0)
        assert client.timeout.pool == pytest.approx(30.0)
    finally:
        await client.aclose()


async def test_a_closed_client_refuses_reuse(
    app_config: Settings,
) -> None:
    tmdb = TMDBClient(app_config=app_config)
    await tmdb.close()
    with pytest.raises(RuntimeError, match="closed"):
        await tmdb.get_details(MediaType.MOVIE, 1)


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


@pytest.mark.parametrize(("idempotent", "attempts"), [(False, 1), (True, 2)])
async def test_writes_are_retried_only_when_idempotent(
    idempotent: bool, attempts: int
) -> None:
    calls = 0

    def handler(_request: httpx2.Request) -> httpx2.Response:
        nonlocal calls
        calls += 1
        return httpx2.Response(503 if calls == 1 else 200)

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(handler)) as client:
        response = await request_with_retry(
            client,
            "PUT",
            "https://server.test/refresh",
            retry_delays=(0,),
            idempotent=idempotent,
        )

    assert calls == attempts
    assert response.status_code == (503 if attempts == 1 else 200)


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


async def test_retries_end_with_the_time_they_have_in_all(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def failing() -> None:
        raise httpx2.ConnectTimeout("timed out")

    async def hanging() -> None:
        await asyncio.Event().wait()

    monkeypatch.setattr(http_module, "_RETRY_BUDGET_SECONDS", 0.01)
    with pytest.raises(httpx2.ReadTimeout, match="deadline exceeded"):
        await retrying(failing, label="test", retry_delays=(3600,))
    with pytest.raises(httpx2.ReadTimeout, match="deadline exceeded"):
        await retrying(hanging, label="test", retry_delays=(0,))
