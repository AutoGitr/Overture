"""Every kind of failure has one status, given in ``routers/errors.py``."""

lazy import logging
lazy from http import HTTPStatus

lazy import httpx2
lazy import pytest
lazy from fastapi import FastAPI
lazy from fastapi.testclient import TestClient

lazy from overture.media_servers.errors import (
    MediaServerError,
    MediaServerUnavailableError,
)
lazy from overture.routers.errors import STATUSES, register_error_handlers, status_of
lazy from overture.utils import errors
lazy from overture.utils.collection_formats import InvalidFormatError
lazy from overture.utils.errors import (
    ConflictError,
    NotFoundError,
    OvertureError,
    UpstreamError,
)
lazy from overture.utils.image_fetch import RateLimitedError
lazy from overture.utils.request_logging import RequestLogging


def test_every_kind_has_a_status() -> None:
    kinds = {
        kind
        for kind in vars(errors).values()
        if isinstance(kind, type) and issubclass(kind, OvertureError)
    }
    assert set(STATUSES) == kinds


@pytest.mark.parametrize(
    ("failure", "status"),
    [
        (InvalidFormatError("x"), HTTPStatus.UNPROCESSABLE_CONTENT),
        (MediaServerError("x"), HTTPStatus.BAD_GATEWAY),
        (MediaServerUnavailableError("x"), HTTPStatus.SERVICE_UNAVAILABLE),
        (RateLimitedError("x"), HTTPStatus.SERVICE_UNAVAILABLE),
        (OvertureError("x"), HTTPStatus.INTERNAL_SERVER_ERROR),
    ],
)
def test_a_failure_is_answered_as_the_nearest_kind_it_has(
    failure: OvertureError, status: HTTPStatus
) -> None:
    assert status_of(failure) is status


def _client() -> TestClient:
    app = FastAPI()
    register_error_handlers(app)
    app.add_middleware(RequestLogging)

    @app.get("/missing")
    async def missing() -> None:
        raise NotFoundError("No such title")

    @app.get("/taken")
    async def taken() -> None:
        raise ConflictError("The name is taken")

    @app.get("/upstream")
    async def upstream() -> None:
        raise UpstreamError("TMDB returned HTTP 500") from httpx2.ReadError("reset")

    return TestClient(app)


def test_a_failure_is_answered_with_its_message() -> None:
    client = _client()
    missing, taken = client.get("/missing"), client.get("/taken")
    assert (missing.status_code, missing.json()) == (404, {"detail": "No such title"})
    assert (taken.status_code, taken.json()) == (409, {"detail": "The name is taken"})


def test_the_log_line_of_a_server_failure_says_why(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG, logger="overture.http")
    client = _client()

    client.get("/upstream")
    client.get("/missing")

    upstream, missing = [
        record.getMessage()
        for record in caplog.records
        if record.name == "overture.http"
    ]
    assert upstream.startswith(
        "GET /upstream -> 502: TMDB returned HTTP 500 (ReadError) in "
    )
    assert missing.startswith("GET /missing -> 404 in ")
