"""The Plex client against a scripted Plex server."""

lazy from collections.abc import AsyncIterator, Callable
lazy from functools import partial
lazy from typing import Any

lazy import httpx2
lazy import pytest

lazy from overture.config import Settings
lazy from overture.db.models.media_item import MediaItem
lazy from overture.domain import MediaType, ServerType
lazy from overture.integrations.http import request_with_retry
lazy from overture.media_servers.adapters import ServerTheme
lazy from overture.media_servers.errors import MediaServerError
lazy from overture.media_servers.plex.client import PlexClient
lazy from overture.media_servers.plex.provider import PlexProvider
lazy from tests.helpers.http_mock import (
    RecordingMockTransport,
    keep_configured_plex_url,
    mock_client_factory,
)
lazy from tests.helpers.media_servers import TEST_SERVER_ID, configure, server_of

THEME = b"theme audio"

type Route = Callable[[httpx2.Request], httpx2.Response]


def _container(key: str, rows: list[dict[str, Any]]) -> httpx2.Response:
    return httpx2.Response(
        200,
        json={"MediaContainer": {key: rows, "size": len(rows), "totalSize": len(rows)}},
    )


def _metadata(*rows: dict[str, Any]) -> httpx2.Response:
    return _container("Metadata", list(rows))


SECTIONS = _container(
    "Directory",
    [
        {"key": "1", "type": "movie", "title": "Movies"},
        {"key": "2", "type": "show", "title": "Shows"},
    ],
)


@pytest.fixture
def routes() -> dict[str, Route]:
    """What the scripted server answers, by path; a test may change it."""
    return {
        "/identity": lambda _r: httpx2.Response(
            200, json={"MediaContainer": {"machineIdentifier": "machine-1"}}
        ),
        "/library/sections/all": lambda _r: SECTIONS,
        "/library/sections/1/all": lambda request: (
            _metadata(
                {
                    "ratingKey": "10",
                    "title": "Alien",
                    "Guid": [{"id": "imdb://tt0078748"}],
                },
                {"ratingKey": "11", "title": "Alien", "Guid": [{"id": "tmdb://999"}]},
            )
            if request.url.params.get("title") == "Alien"
            else _metadata()
        ),
        "/library/metadata/20/children": lambda _r: _metadata(
            {"ratingKey": "21", "index": 0}, {"ratingKey": "22", "index": 1}
        ),
        "/library/metadata/10": lambda _r: _metadata(
            {"ratingKey": "10", "theme": "/t/1"}
        ),
        "/library/metadata/11": lambda _r: _metadata({"ratingKey": "11"}),
        "/library/metadata/10/theme": lambda _r: httpx2.Response(200, content=THEME),
    }


@pytest.fixture
async def plex(
    app_config: Settings, monkeypatch: pytest.MonkeyPatch, routes: dict[str, Route]
) -> AsyncIterator[tuple[PlexClient, RecordingMockTransport]]:
    configure(app_config, type=ServerType.PLEX)
    configure(app_config, url="http://plex.test:32400")
    monkeypatch.setattr(PlexClient, "resolve_secure_url", keep_configured_plex_url)
    factory, transport = mock_client_factory(
        lambda request: routes.get(request.url.path, lambda _r: httpx2.Response(404))(
            request
        )
    )
    client = PlexClient(
        server=server_of(app_config), app_config=app_config, client_factory=factory
    )
    yield client, transport
    await client.close()


def _movie(**ids: Any) -> MediaItem:
    return MediaItem(id=1, media_type=MediaType.MOVIE, title="Alien", **ids)


async def test_an_item_is_found_by_any_of_its_ids_in_libraries_of_its_type(
    plex: tuple[PlexClient, RecordingMockTransport],
) -> None:
    client, transport = plex

    assert await client.find_item_id(_movie(tmdb_id=999)) == "11"
    assert await client.find_item_id(_movie(tmdb_id=999)) == "11"
    assert await client.find_item_id(_movie(imdb_id="tt0078748")) == "10"
    assert await client.find_item_id(_movie(tmdb_id=1)) is None

    searched = [
        request.url.path
        for request in transport.requests
        if request.url.path.startswith("/library/sections/")
        and request.url.path != "/library/sections/all"
    ]
    # The repeated lookup is answered from memory; shows are never searched.
    assert searched == ["/library/sections/1/all"] * 3


async def test_a_season_is_found_by_its_number(
    plex: tuple[PlexClient, RecordingMockTransport],
) -> None:
    client, _ = plex

    assert await client.find_season_id("20", 1) == "22"
    assert await client.find_season_id("20", 7) is None


async def test_an_item_plays_its_theme_from_the_server_origin(
    plex: tuple[PlexClient, RecordingMockTransport],
) -> None:
    client, _ = plex

    assert await client.get_theme_songs("10") == [
        ServerTheme(id="/t/1", url="http://plex.test:32400/library/metadata/10/theme")
    ]
    assert await client.get_theme_songs("11") == []


async def test_a_smart_collection_filter_is_read_from_its_content_uri(
    plex: tuple[PlexClient, RecordingMockTransport],
    routes: dict[str, Route],
    app_config: Settings,
) -> None:
    client, _ = plex
    routes["/library/metadata/40"] = lambda _r: _metadata(
        {
            "ratingKey": "40",
            "smart": "1",
            "content": "/library/sections/1/all?type=1&genre=5&sort=titleSort",
        }
    )
    provider = PlexProvider(
        server=server_of(app_config),
        server_id=TEST_SERVER_ID,
        app_config=app_config,
        client=client,
    )

    assert provider.collections is not None
    assert provider.collections.smart is not None
    assert await provider.collections.smart.filter_of("40") == "genre=5&sort=titleSort"


async def test_a_filter_preview_sends_the_filter_with_the_page_bounds(
    plex: tuple[PlexClient, RecordingMockTransport],
) -> None:
    client, transport = plex

    await client.find_matching("1", MediaType.MOVIE, "title%3D=Alien", 2)

    params = transport.requests[-1].url.params
    assert (params["type"], params["title="], params["X-Plex-Container-Size"]) == (
        "1",
        "Alien",
        "2",
    )


async def test_the_connection_test_reads_the_server_identity(
    plex: tuple[PlexClient, RecordingMockTransport],
) -> None:
    client, _ = plex

    assert await client.test_connection()
    assert await client.get_machine_identifier() == "machine-1"


async def test_an_unreachable_server_fails_the_connection_test(
    plex: tuple[PlexClient, RecordingMockTransport],
    routes: dict[str, Route],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, _ = plex
    monkeypatch.setattr(
        "overture.media_servers.http_client.request_with_retry",
        partial(request_with_retry, retry_delays=(0, 0)),
    )
    routes["/identity"] = lambda _r: httpx2.Response(500)

    assert not await client.test_connection()
    assert await client.get_machine_identifier() is None


@pytest.mark.parametrize(
    ("headers", "message"),
    [
        ({"X-Plex-Container-Total-Size": "many"}, "invalid pagination headers"),
        ({"X-Plex-Container-Total-Size": "5"}, "conflicting pagination metadata"),
    ],
)
async def test_pagination_headers_must_agree_with_the_listing(
    app_config: Settings,
    monkeypatch: pytest.MonkeyPatch,
    headers: dict[str, str],
    message: str,
) -> None:
    monkeypatch.setattr(PlexClient, "resolve_secure_url", keep_configured_plex_url)
    rows = [{"key": "1", "type": "movie"}]
    factory, _ = mock_client_factory(
        lambda _r: httpx2.Response(
            200,
            headers=headers,
            json={"MediaContainer": {"Directory": rows, "size": 1, "totalSize": 1}},
        )
    )
    client = PlexClient(
        server=server_of(app_config), app_config=app_config, client_factory=factory
    )

    with pytest.raises(MediaServerError, match=message):
        await client.get_sections()
    await client.close()


@pytest.mark.parametrize(
    "thumb",
    ["ftp://plex.test/thumb", "http://user@plex.test/thumb", "https:///thumb"],
)
async def test_an_art_url_must_be_a_plain_web_address(
    plex: tuple[PlexClient, RecordingMockTransport],
    routes: dict[str, Route],
    thumb: str,
) -> None:
    client, _ = plex
    routes["/library/metadata/30"] = lambda _r: _metadata(
        {"ratingKey": "30", "thumb": thumb}
    )

    with pytest.raises(MediaServerError, match="invalid asset URL"):
        await client.get_art_url("30", "thumb")


async def test_show_stream_metadata_reads_episode_filters_and_flags(
    plex: tuple[PlexClient, RecordingMockTransport],
    routes: dict[str, Route],
) -> None:
    client, _ = plex
    choices_by_field = {
        # A server set to German names it in German; the code names it alike.
        "audioLanguage": [{"key": "eng", "title": "Englisch"}],
        "subtitleLanguage": [{"key": "fre", "title": "French"}],
        "videoCodec": [{"key": "hevc", "title": "hevc"}],
        "audioCodec": [{"key": "eac3", "title": "eac3"}],
        "subtitleCodec": [{"key": "ass", "title": "ass"}],
        "audioLayout": [{"key": "5.1(side)", "title": "5.1(side)"}],
    }
    for field_name, directory in choices_by_field.items():
        routes[f"/library/sections/2/{field_name}"] = lambda _r, d=directory: (
            httpx2.Response(200, json={"MediaContainer": {"Directory": d}})
        )

    def section_shows(request: httpx2.Request) -> httpx2.Response:
        params = request.url.params
        if "episode.dovi" in params or "episode.audioLanguage" in params:
            rows = [{"ratingKey": "20"}]
        else:
            rows = []
        return httpx2.Response(200, json={"MediaContainer": {"Metadata": rows}})

    routes["/library/sections/2/all"] = section_shows

    result = await client.get_show_stream_metadata("2")
    assert set(result) == {"20"}
    meta = result["20"]
    assert meta.audio_languages == {"English"}
    assert meta.hdr is True
    assert meta.dolby_vision is True
    assert meta.atmos is False


@pytest.mark.parametrize(
    ("shown", "moves"),
    [
        (["a", "b", "recent"], []),
        (["recent", "a", "b"], [("a", None), ("b", "a")]),
        (["a", "c", "b"], [("b", "a")]),
        # A row Plex does not list yet is moved all the same, and fails there.
        (["b"], [("a", None)]),
    ],
)
async def test_only_home_rows_out_of_their_place_move(
    plex: tuple[PlexClient, RecordingMockTransport],
    routes: dict[str, Route],
    shown: list[str],
    moves: list[tuple[str, str | None]],
) -> None:
    client, transport = plex
    path = "/hubs/sections/1/manage"
    routes[path] = lambda _r: httpx2.Response(
        200,
        json={
            "MediaContainer": {
                "Hub": [{"identifier": f"custom.collection.1.{key}"} for key in shown]
            }
        },
    )
    for key in ("a", "b"):
        routes[f"{path}/custom.collection.1.{key}/move"] = lambda _r: httpx2.Response(
            200
        )

    await client.order_collection_hubs("1", ["a", "b"])

    assert [
        (request.url.path.split(".")[-1].split("/")[0], request.url.params.get("after"))
        for request in transport.requests
        if request.method == "PUT"
    ] == [(key, after and f"custom.collection.1.{after}") for key, after in moves]
    writes = len(transport.requests)
    await client.order_collection_hubs("1", [])
    assert len(transport.requests) == writes
