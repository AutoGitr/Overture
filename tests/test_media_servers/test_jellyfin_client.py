"""The Jellyfin provider against a scripted Jellyfin server."""

lazy from collections.abc import AsyncIterator, Callable, Iterator
lazy from datetime import UTC, datetime
lazy from typing import Any

lazy import httpx2
lazy import pytest

lazy from overture.config import Settings
lazy from overture.db.models.media_item import MediaItem
lazy from overture.domain import (
    ArtType,
    CollectionMode,
    CollectionOrder,
    MediaType,
    ServerType,
)
lazy from overture.media_servers.adapters import MAX_SEASONS_PER_SHOW, CollectionDetails
lazy from overture.media_servers.collections import ServerCollections
lazy from overture.media_servers.errors import MediaServerError
lazy from overture.media_servers.jellyfin.client import (
    JellyfinClient,
    mediabrowser_stream_metadata,
)
lazy from overture.media_servers.jellyfin.provider import JellyfinProvider
lazy from tests.helpers.http_mock import RecordingMockTransport, mock_client_factory
lazy from tests.helpers.media_servers import TEST_SERVER_ID, configure, server_of

type Route = Callable[[httpx2.Request], httpx2.Response]

ADMIN = {"Id": "admin", "Policy": {"IsAdministrator": True}}


def _json(value: object) -> Route:
    return lambda _request: httpx2.Response(200, json=value)


def _items(*rows: dict[str, Any]) -> Route:
    return _json({"Items": rows, "TotalRecordCount": len(rows)})


@pytest.fixture
def routes() -> dict[str, Route]:
    """What the scripted server answers, by path; a test may change it."""
    return {"/Users": _json([ADMIN])}


@pytest.fixture
async def jellyfin(
    app_config: Settings, routes: dict[str, Route]
) -> AsyncIterator[tuple[JellyfinProvider, RecordingMockTransport]]:
    configure(app_config, type=ServerType.JELLYFIN, url="http://jellyfin.test")
    factory, transport = mock_client_factory(
        lambda request: routes.get(request.url.path, lambda _r: httpx2.Response(404))(
            request
        )
    )
    server = server_of(app_config)
    client = JellyfinClient(server=server, client_factory=factory)
    yield (
        JellyfinProvider(
            server=server,
            server_id=TEST_SERVER_ID,
            app_config=app_config,
            client=client,
        ),
        transport,
    )
    await client.close()


def _collections(provider: JellyfinProvider) -> ServerCollections:
    assert provider.collections is not None
    return provider.collections


def _writes(transport: RecordingMockTransport) -> list[tuple[str, str]]:
    return [
        (request.method, request.url.path)
        for request in transport.requests
        if request.method != "GET"
    ]


async def test_boxsets_are_found_changed_and_deleted_on_the_server(
    jellyfin: tuple[JellyfinProvider, RecordingMockTransport],
    routes: dict[str, Route],
) -> None:
    provider, transport = jellyfin
    collections = _collections(provider)
    saga = {"Id": "box", "Name": "Saga", "LockData": True}

    def items(request: httpx2.Request) -> httpx2.Response:
        params = request.url.params
        if params.get("parentId") == "box":
            return _items({"Id": "m1"})(request)
        if params.get("ids", "box") == "box":
            return _items(saga)(request)
        return _items()(request)

    def accepted(_request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(204)

    routes |= {
        "/Items": items,
        "/Items/box": lambda request: (
            _json(saga)(request) if request.method == "GET" else accepted(request)
        ),
        "/Collections/box/Items": accepted,
        "/Items/box/Images/Primary": accepted,
    }

    found = await collections.find("1:lib", "SAGA", MediaType.MOVIE)
    assert found is not None
    assert (found.id, found.member_ids) == ("box", ("m1",))
    assert await collections.find("1:lib", "Other", MediaType.MOVIE) is None
    assert await collections.exists("box")
    assert not await collections.exists("gone")
    assert await collections.member_ids("box") == ["m1"]
    await collections.set_members("box", ["m1", "m2"], order=CollectionOrder.CUSTOM)
    await collections.update_details(
        "box",
        "1:lib",
        CollectionDetails(
            title="Saga",
            summary="",
            sort_title="",
            mode=CollectionMode.DEFAULT,
            order=CollectionOrder.RELEASE_ASC,
            smart=False,
            visible_home=False,
        ),
    )
    await collections.upload_art("box", ArtType.POSTER, b"image", "image/png")
    await collections.delete("box")

    assert _writes(transport) == [
        ("POST", "/Collections/box/Items"),
        ("POST", "/Items/box"),
        ("POST", "/Items/box/Images/Primary"),
        ("DELETE", "/Items/box"),
    ]


async def test_an_items_assets_are_read_and_deleted_by_its_id(
    jellyfin: tuple[JellyfinProvider, RecordingMockTransport],
    routes: dict[str, Route],
) -> None:
    provider, transport = jellyfin
    routes |= {
        "/Items/m1/Images/Primary": lambda _r: httpx2.Response(200),
        "/Items/theme": lambda _r: httpx2.Response(204),
    }
    poster = "http://jellyfin.test/Items/m1/Images/Primary"

    assert await provider.get_active_art_url("m1", ArtType.POSTER) == poster
    request = await provider.build_collection_image_request(
        "m1", ArtType.POSTER, None, current_url="ignored"
    )
    assert request.url.startswith(poster)
    await provider.delete_art("m1", ArtType.POSTER)
    await provider.delete_theme("m1", None)
    await provider.delete_theme("m1", "theme")

    assert _writes(transport)[1:] == [
        ("DELETE", "/Items/m1/Images/Primary"),
        ("DELETE", "/Items/theme"),
    ]


async def test_an_item_and_its_season_are_found_by_what_names_them(
    jellyfin: tuple[JellyfinProvider, RecordingMockTransport],
    routes: dict[str, Route],
) -> None:
    client = jellyfin[0].client
    routes |= {
        "/Items": _items(
            {"Id": "other", "ProviderIds": {"Tmdb": "1"}},
            {"Id": "show", "ProviderIds": {"Tmdb": "2"}},
        ),
        "/Shows/show/Seasons": _items(
            {"Id": "s0", "IndexNumber": 0}, {"Id": "s1", "IndexNumber": 1}
        ),
    }

    def show(**ids: Any) -> MediaItem:
        return MediaItem(id=1, media_type=MediaType.SHOW, title="Show", **ids)

    assert await client.find_item_id(show()) is None
    assert await client.find_item_id(show(tmdb_id=2)) == "show"
    assert await client.find_item_id(show(tmdb_id=3)) is None
    assert await client.find_season_id("show", 1) == "s1"
    assert await client.find_season_id("show", 2) is None


async def test_answers_that_do_not_hold_what_was_asked_for_are_errors(
    jellyfin: tuple[JellyfinProvider, RecordingMockTransport],
    routes: dict[str, Route],
) -> None:
    client = jellyfin[0].client
    routes |= {
        "/Users": _json([{"Id": "viewer"}]),
        "/Items": _items(),
        "/Collections": _json({}),
    }

    with pytest.raises(MediaServerError, match="has no administrator"):
        await client.get_boxset_member_ids("box")
    with pytest.raises(MediaServerError, match="did not return item m1"):
        await client.get_item("m1")
    with pytest.raises(MediaServerError, match="did not return the new collection"):
        await client.create_collection("Saga", ["m1"])
    assert not await client.test_connection()


async def test_a_remote_image_without_a_usable_address_is_not_offered(
    jellyfin: tuple[JellyfinProvider, RecordingMockTransport],
    routes: dict[str, Route],
) -> None:
    routes["/Items/m1/RemoteImages"] = _json(
        {
            "Images": [
                {"Url": "http://images.test:99999/a.jpg"},
                {"Url": "https://images.test/b.jpg"},
            ],
            "TotalRecordCount": 2,
        }
    )

    candidates = await jellyfin[0].client.get_art_candidates("m1", ArtType.POSTER)

    assert [entry.url for entry in candidates] == ["https://images.test/b.jpg"]


async def test_an_item_without_a_path_keeps_its_backdrops(
    jellyfin: tuple[JellyfinProvider, RecordingMockTransport],
    routes: dict[str, Route],
) -> None:
    provider, transport = jellyfin
    routes["/Items"] = _items({"Id": "m1"})

    await provider.client.drop_downloaded_backdrops("m1")

    assert _writes(transport) == []


def _show_library(
    provider: JellyfinProvider,
    monkeypatch: pytest.MonkeyPatch,
    seasons: list[dict[str, Any]],
    **show: Any,
) -> None:
    """One library holding one show and these *seasons*."""

    async def sections() -> list[dict[str, Any]]:
        return [{"ItemId": "lib1", "CollectionType": "tvshows"}]

    async def list_seasons(_parent: str) -> AsyncIterator[list[dict[str, Any]]]:
        yield seasons

    async def items(*_args: str) -> AsyncIterator[list[dict[str, Any]]]:
        yield [{"Id": "show", "Name": "Show", **show}]

    monkeypatch.setattr(provider.client, "get_sections", sections)
    monkeypatch.setattr(provider.client, "iter_seasons", list_seasons)
    monkeypatch.setattr(provider.client, "iter_section_items", items)


def _bad_seasons() -> Iterator[tuple[list[dict[str, Any]], str]]:
    season = {"Id": "s1", "SeriesId": "show"}
    yield [{"Id": "s1"}], "invalid season listing"
    yield [season, season], "invalid season listing"
    yield (
        [{**season, "Id": str(n)} for n in range(MAX_SEASONS_PER_SHOW + 1)],
        "too many seasons",
    )


@pytest.mark.parametrize(("seasons", "reason"), list(_bad_seasons()))
async def test_a_season_listing_that_cannot_be_right_fails_the_sync(
    jellyfin: tuple[JellyfinProvider, RecordingMockTransport],
    monkeypatch: pytest.MonkeyPatch,
    seasons: list[dict[str, Any]],
    reason: str,
) -> None:
    provider, _ = jellyfin
    _show_library(provider, monkeypatch, seasons, Etag="etag")

    with pytest.raises(MediaServerError, match=reason):
        [page async for page in provider.iter_items(None)]


async def test_a_title_needs_the_version_jellyfin_gives_it(
    jellyfin: tuple[JellyfinProvider, RecordingMockTransport],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider, _ = jellyfin
    _show_library(provider, monkeypatch, [])

    with pytest.raises(MediaServerError, match="without an Etag"):
        [page async for page in provider.iter_items(None)]


async def test_a_poll_yields_no_page_without_a_changed_title(
    jellyfin: tuple[JellyfinProvider, RecordingMockTransport],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider, _ = jellyfin
    _show_library(
        provider, monkeypatch, [], Etag="etag", DateCreated="2026-01-01T00:00:00Z"
    )
    since = datetime(2026, 2, 1, tzinfo=UTC)

    assert [page async for page in provider.iter_items_since(since)] == []
    [show] = [item async for page in provider.iter_items(None) for item in page]
    assert show.seasons == []


def test_streams_that_say_nothing_record_nothing() -> None:
    meta = mediabrowser_stream_metadata(
        {
            "Id": "m1",
            "MediaStreams": [
                {"Type": "Video", "VideoRange": "SDR"},
                {"Type": "Audio"},
                {"Type": "Subtitle"},
                {"Type": "EmbeddedImage"},
            ],
        }
    )

    assert meta.seen_media
    assert not (meta.hdr)
    assert not (meta.atmos)
    assert not (
        meta.video_codecs
        | meta.audio_codecs
        | meta.audio_languages
        | meta.audio_layouts
        | meta.subtitle_codecs
        | meta.subtitle_languages
    )


def test_streams_name_their_codecs_languages_and_layouts() -> None:
    meta = mediabrowser_stream_metadata(
        {
            "Id": "m1",
            "MediaStreams": [
                {"Type": "Video", "Codec": "hevc", "VideoRangeType": "DOVI"},
                {
                    "Type": "Audio",
                    "Codec": "eac3",
                    "Language": "eng",
                    "Channels": 6,
                    "AudioSpatialFormat": "DolbyAtmos",
                },
                {"Type": "Subtitle", "Codec": "ass", "Language": "fre"},
            ],
        }
    )

    assert (meta.video_codecs, meta.audio_codecs) == ({"HEVC"}, {"EAC3"})
    assert (meta.audio_languages, meta.audio_layouts) == ({"English"}, {"5.1"})
    assert (meta.subtitle_codecs, meta.subtitle_languages) == ({"ASS"}, {"French"})
    assert (meta.hdr, meta.dolby_vision, meta.atmos) == (True, True, True)
