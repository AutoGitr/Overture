"""Authenticated library endpoints distinguish empty servers from failed requests."""

lazy from pathlib import Path

lazy import pytest
lazy from fastapi import FastAPI
lazy from fastapi.testclient import TestClient

lazy from overture.config import Settings
lazy from overture.db.session import Database
lazy from overture.domain import ServerType
lazy from overture.media_servers.adapters import ServerSection
lazy from overture.media_servers.errors import (
    MediaServerError,
    MediaServerUnavailableError,
)
lazy from overture.media_servers.jellyfin.provider import JellyfinProvider
lazy from tests.helpers.media_servers import TEST_SERVER_ID, server_of
lazy from tests.helpers.runtime_helpers import (
    NoopProviderRegistry,
    make_runtime,
)


@pytest.mark.parametrize(
    ("failure", "status"),
    [(None, 200), (MediaServerError, 502), (MediaServerUnavailableError, 503)],
)
def test_library_http_error_contract(
    tmp_path: Path,
    failure: type[MediaServerError] | None,
    status: int,
    authenticated_client: TestClient,
    test_app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
    *,
    app_config: Settings,
    database: Database,
) -> None:
    provider = JellyfinProvider(
        server=server_of(app_config, ServerType.JELLYFIN),
        server_id=TEST_SERVER_ID,
        app_config=app_config,
    )

    async def sections() -> list[ServerSection]:
        if failure is not None:
            raise failure("Media server is unavailable")
        return []

    monkeypatch.setattr(provider, "get_sections", sections)
    monkeypatch.setattr(
        test_app.state,
        "runtime",
        make_runtime(
            config_dir=tmp_path,
            provider_registry=NoopProviderRegistry(provider),
            app_config=app_config,
            database=database,
        ),
        raising=False,
    )
    response = authenticated_client.get("/api/media-server/libraries")
    assert response.status_code == status
    assert response.json() == (
        [] if failure is None else {"detail": "Media server is unavailable"}
    )
