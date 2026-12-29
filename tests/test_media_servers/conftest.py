"""Providers over scripted servers."""

lazy from collections.abc import AsyncIterator, Callable
lazy from functools import partial
lazy from typing import Any

lazy import pytest

lazy from overture.config import Settings
lazy from overture.domain import ServerType
lazy from overture.integrations.http import request_with_retry
lazy from overture.media_servers.jellyfin.provider import JellyfinProvider
lazy from overture.media_servers.plex.provider import PlexProvider
lazy from tests.helpers.scripted_servers import Scripted

type Serve = Callable[[ServerType], Scripted[Any]]


@pytest.fixture(autouse=True)
def _retry_at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "overture.media_servers.connection.request_with_retry",
        partial(request_with_retry, retry_delays=(0, 0)),
    )


@pytest.fixture(autouse=True)
def _settle_at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("overture.media_servers.emby.collections._SETTLE_SECONDS", 0)


@pytest.fixture
async def serve(app_config: Settings) -> AsyncIterator[Serve]:
    """Build a provider over a scripted server of a kind."""
    built: list[Scripted[Any]] = []

    def build(kind: ServerType) -> Scripted[Any]:
        built.append(Scripted(kind, app_config))
        return built[-1]

    yield build
    for server in built:
        await server.provider.close()


@pytest.fixture
def plex(serve: Serve) -> Scripted[PlexProvider]:
    return serve(ServerType.PLEX)


@pytest.fixture
def jellyfin(serve: Serve) -> Scripted[JellyfinProvider]:
    return serve(ServerType.JELLYFIN)


@pytest.fixture
def emby(serve: Serve) -> Scripted[JellyfinProvider]:
    return serve(ServerType.EMBY)


@pytest.fixture(params=[ServerType.JELLYFIN, ServerType.EMBY])
def media_browser(
    request: pytest.FixtureRequest, serve: Serve
) -> Scripted[JellyfinProvider]:
    """Jellyfin, then Emby."""
    return serve(request.param)


@pytest.fixture(params=list(ServerType))
def any_server(request: pytest.FixtureRequest, serve: Serve) -> Scripted[Any]:
    """Each kind of server in turn."""
    return serve(request.param)
