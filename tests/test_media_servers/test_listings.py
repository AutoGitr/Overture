"""An answer that cannot be a whole listing is an error, never fewer titles."""

lazy from typing import Any

lazy import httpx2
lazy import pytest

lazy from overture.domain import ArtType, MediaServerState, ServerType
lazy from overture.media_servers.adapters import (
    audio_layout_label,
    stream_codec_label,
    stream_language_label,
)
lazy from overture.media_servers.errors import (
    MediaServerError,
    MediaServerUnavailableError,
)
lazy from overture.media_servers.health import MediaServerHealth
lazy from overture.media_servers.jellyfin.connection import JellyfinConnection
lazy from overture.media_servers.jellyfin.provider import JellyfinProvider
lazy from overture.media_servers.plex.provider import PlexProvider
lazy from overture.media_servers.wire import media_browser_items
lazy from tests.helpers.scripted_servers import (
    TOKEN,
    Scripted,
    answer,
    items,
    plex_rows,
    query,
)

_MOVIE = {"ItemId": "1", "Name": "Movies", "CollectionType": "movies"}


def _movies(server: Scripted[Any], *pages: object) -> None:
    """Have the server list one library of movies, answering *pages* in turn."""
    server.routes |= {
        "/library/sections/all": plex_rows(
            {"key": "1", "type": "movie"}, key="Directory"
        ),
        "/Library/VirtualFolders": answer([_MOVIE]),
        "/Library/VirtualFolders/Query": items(_MOVIE),
    }
    left = list(pages)

    def page(_request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, json=left.pop(0))

    server.routes["/library/sections/1/all"] = server.routes["/Items"] = page


def _page(
    server: Scripted[Any], *rows: dict[str, Any], total: int | None, offset: int = 0
) -> dict[str, Any]:
    """One page of a listing, as the kind of server words it."""
    if server.kind is ServerType.PLEX:
        found = {"Metadata": rows, "totalSize": total, "offset": offset}
        return {"MediaContainer": found}
    return {"Items": rows, "TotalRecordCount": total, "StartIndex": offset}


def _row(server: Scripted[Any], key: str, **fields: object) -> dict[str, Any]:
    if server.kind is ServerType.PLEX:
        return {"ratingKey": key, **fields}
    return {"Id": key, "Etag": "v1", **fields}


@pytest.mark.parametrize("payload", [[], {}, {"unexpected": "payload"}])
async def test_an_answer_that_is_no_listing_is_refused(
    any_server: Scripted[Any], payload: object
) -> None:
    _movies(any_server, payload)

    with pytest.raises(MediaServerError):
        await any_server.listing()


@pytest.mark.parametrize(
    "failure",
    [
        "no total",
        "negative total",
        "no ID",
        "empty ID",
        "wrong field type",
        "duplicate IDs",
        "more than its total",
        "early end",
        "changed total",
        "wrong offset",
    ],
)
async def test_a_listing_that_contradicts_itself_is_refused(
    any_server: Scripted[Any], failure: str
) -> None:
    server = any_server
    one, two = _row(server, "1"), _row(server, "2")
    first = _page(server, one, total=2)
    pages = {
        "no total": [_page(server, one, total=None)],
        "negative total": [_page(server, one, total=-1)],
        "no ID": [_page(server, {"title": "Unknown"}, total=1)],
        "empty ID": [_page(server, _row(server, ""), total=1)],
        "wrong field type": [
            _page(server, {**one, "year": "x", "ProductionYear": "x"}, total=1)
        ],
        "duplicate IDs": [_page(server, one, one, total=2)],
        "more than its total": [_page(server, one, two, total=1)],
        "early end": [first, _page(server, total=2, offset=1)],
        "changed total": [first, _page(server, two, total=3, offset=1)],
        "wrong offset": [first, _page(server, two, total=2)],
    }[failure]
    _movies(server, *pages)
    server.routes["/library/metadata/1"] = plex_rows({"ratingKey": "1"})

    with pytest.raises(MediaServerError):
        await server.listing()


async def test_text_that_is_no_json_is_refused(any_server: Scripted[Any]) -> None:
    any_server.routes["*"] = lambda _request: httpx2.Response(200, text="<html>")

    with pytest.raises(MediaServerError, match="invalid JSON"):
        await any_server.provider.get_sections()


async def test_a_page_larger_than_asked_for_is_refused(
    media_browser: Scripted[JellyfinProvider], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(JellyfinConnection, "_PAGE_SIZE", 2)
    rows = [_row(media_browser, key) for key in "123"]
    _movies(media_browser, _page(media_browser, *rows, total=3))

    with pytest.raises(MediaServerError, match="oversized page"):
        await media_browser.listing()


async def test_a_server_repeating_its_artwork_page_is_refused(
    media_browser: Scripted[JellyfinProvider], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The images have no IDs, so the same full page again is the only sign."""
    monkeypatch.setattr(JellyfinConnection, "_PAGE_SIZE", 2)
    image = {"Url": "https://images.test/a.jpg", "Type": "Primary"}
    media_browser.routes["/Items/1/RemoteImages"] = answer({"Images": [image, image]})

    with pytest.raises(MediaServerError, match="repeated a page"):
        await media_browser.provider.get_art_candidates("1", ArtType.POSTER)


@pytest.mark.parametrize("metadata", [{"TotalRecordCount": 2}, {"StartIndex": 1}])
def test_a_listing_read_in_one_answer_must_be_whole(metadata: dict[str, int]) -> None:
    with pytest.raises(MediaServerError):
        media_browser_items({"Items": [{"Id": "1"}], **metadata})


async def test_fields_without_a_value_are_read_as_absent(
    media_browser: Scripted[JellyfinProvider],
) -> None:
    row = _row(media_browser, "1", Name=None, ImageTags=None, ProviderIds=None)
    _movies(media_browser, _page(media_browser, row, total=1))

    [item] = await media_browser.listing()

    assert (item.id, item.title, item.poster_url, item.guids) == ("1", "", None, {})


async def test_a_plex_section_without_items_or_type(
    plex: Scripted[PlexProvider],
) -> None:
    _movies(plex, {"MediaContainer": {"size": 0, "totalSize": 0}})
    assert await plex.listing() == []

    # Beside a show's seasons Plex lists an "All episodes" folder that is none.
    folder = {"leafCount": 84, "thumb": "/thumb", "title": "All episodes"}
    season = {"ratingKey": "10", "index": 1}
    container = {"size": 1, "totalSize": 1, "Directory": [folder]}
    plex.routes |= {
        "/library/metadata/1/children": answer(
            {"MediaContainer": {**container, "Metadata": [season]}}
        ),
        "/library/sections/all": answer({"MediaContainer": container}),
    }
    assert await plex.provider.find_season_id("1", 1) == "10"
    with pytest.raises(MediaServerError):
        await plex.provider.get_sections()


@pytest.mark.parametrize(
    ("total", "message"),
    [
        ("many", "invalid pagination headers"),
        ("5", "conflicting pagination metadata"),
        ("1", None),
    ],
)
async def test_plex_pagination_headers_must_agree_with_the_listing(
    plex: Scripted[PlexProvider], total: str, message: str | None
) -> None:
    listed = plex_rows({"key": "1", "type": "movie"}, key="Directory")

    def handle(request: httpx2.Request) -> httpx2.Response:
        response = listed(request)
        response.headers["X-Plex-Container-Total-Size"] = total
        return response

    plex.routes["*"] = handle

    if message is None:
        assert [section.key for section in await plex.provider.get_sections()] == ["1"]
        return
    with pytest.raises(MediaServerError, match=message):
        await plex.provider.get_sections()


def _serve_pages(plex: Scripted[PlexProvider], sizes: dict[int, int]) -> None:
    """Serve 10 movies in pages of 3, or of what *sizes* says for an offset."""
    _movies(plex)

    def page(request: httpx2.Request) -> httpx2.Response:
        offset = int(request.url.params["X-Plex-Container-Start"])
        keys = range(offset, min(10, offset + sizes.get(offset, 3)))
        rows = [_row(plex, str(key)) for key in keys]
        payload = _page(plex, *rows, total=10, offset=offset)
        return httpx2.Response(200, json=payload)

    def details(request: httpx2.Request) -> httpx2.Response:
        keys = request.url.path.rpartition("/")[2].split(",")
        return plex_rows(*(_row(plex, key) for key in keys))(request)

    plex.routes |= {"/library/sections/1/all": page, "*": details}


async def test_plex_pages_read_ahead_arrive_complete_and_in_order(
    plex: Scripted[PlexProvider],
) -> None:
    _serve_pages(plex, {})

    assert [item.id for item in await plex.listing()] == [str(n) for n in range(10)]

    offsets = [
        query(request)["x-Plex-Container-Start"]
        for request in plex.requests
        if plex.path(request) == "/library/sections/1/all"
    ]
    assert sorted(offsets) == ["0", "3", "6", "9"]


async def test_a_short_plex_page_before_the_end_is_refused(
    plex: Scripted[PlexProvider],
) -> None:
    _serve_pages(plex, {3: 2})

    with pytest.raises(MediaServerError, match="inconsistent page size"):
        await plex.listing()


@pytest.mark.parametrize(
    ("status", "state", "variable", "tries"),
    [
        (401, MediaServerState.REJECTED, "api_key", 1),
        (403, MediaServerState.REJECTED, "api_key", 1),
        (302, MediaServerState.REACHABLE, None, 1),
        (404, MediaServerState.REACHABLE, None, 1),
        (503, MediaServerState.UNREACHABLE, "url", 3),
        (None, MediaServerState.UNREACHABLE, "url", 3),
    ],
)
async def test_a_failed_request_says_what_to_check_and_whether_the_server_answers(
    any_server: Scripted[Any],
    status: int | None,
    state: MediaServerState,
    variable: str | None,
    tries: int,
) -> None:
    provider = any_server.provider

    def refuse(request: httpx2.Request) -> httpx2.Response:
        if status is None:
            raise httpx2.ReadTimeout(TOKEN, request=request)
        headers = {"Location": "https://attacker.test/"}
        return httpx2.Response(status, headers=headers, text=f"{TOKEN} internals")

    any_server.routes["*"] = refuse
    changes: list[MediaServerHealth] = []
    provider.health.listen(lambda: changes.append(provider.health.current))

    with pytest.raises(MediaServerError) as failed:
        await provider.get_sections()

    unavailable = isinstance(failed.value, MediaServerUnavailableError)
    assert unavailable is (state is MediaServerState.UNREACHABLE)
    assert TOKEN not in str(failed.value)
    if status in {302, 404}:
        assert failed.value.upstream_status_code == status
    assert len(any_server.requests) == tries
    # Each failure names the variable of this server to check.
    hint = provider.server.variable(variable) if variable else ""
    assert hint in str(failed.value)
    assert provider.health.current == MediaServerHealth(
        state, hint and str(failed.value)
    )
    # A repeated outcome is no change, so it is announced once.
    with pytest.raises(MediaServerError):
        await provider.get_sections()
    assert changes == [provider.health.current]


async def test_a_failed_write_is_not_sent_again(any_server: Scripted[Any]) -> None:
    any_server.routes["*"] = answer(status=503)

    with pytest.raises(MediaServerError):
        await any_server.provider.delete_art("1", ArtType.POSTER)

    assert len(any_server.requests) == 1


async def test_a_server_last_seen_down_is_asked_again_before_work(
    any_server: Scripted[Any],
) -> None:
    provider, routes = any_server.provider, any_server.routes
    await provider.require_reachable()
    assert any_server.sent() == []
    assert await provider.test_connection()

    up = dict(routes)
    routes.clear()
    routes["*"] = answer(status=503)
    with pytest.raises(MediaServerError):
        await provider.get_sections()
    with pytest.raises(MediaServerError, match="unavailable"):
        await provider.require_reachable()

    routes |= up
    await provider.require_reachable()
    assert provider.health.current.state is MediaServerState.REACHABLE


def test_streams_are_labelled_by_what_the_server_says_of_them() -> None:
    assert stream_language_label("Klingon", "xx") == "Klingon"
    assert stream_language_label("French", "xx") == "French"
    assert stream_language_label(None, "xx") == "xx"
    assert stream_language_label("Unknown", "und") is None
    assert stream_codec_label("pcm_s16le") == "PCM"
    assert audio_layout_label("(side)", 6) == "5.1"
    assert audio_layout_label(None, 11) == "11.0"
    assert audio_layout_label("stereo(downmix)") == "Stereo"
