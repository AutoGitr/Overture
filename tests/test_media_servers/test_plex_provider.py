"""Adapting a Plex server's titles, artwork and themes to the shared contract."""

lazy import asyncio
lazy import re
lazy from datetime import UTC, datetime
lazy from typing import Any

lazy import httpx2
lazy import pytest

lazy from overture.domain import (
    ArtType,
    ImageSize,
    MediaType,
    ServerAsset,
    TermKind,
)
lazy from overture.media_servers.adapters import ServerTheme, StreamMetadata
lazy from overture.media_servers.errors import MediaServerError
lazy from overture.media_servers.plex import provider as provider_module
lazy from overture.media_servers.plex.provider import PlexProvider
lazy from overture.utils.image_fetch import RateLimitedError
lazy from tests.helpers.scripted_servers import (
    TOKEN,
    URL,
    Answer,
    Scripted,
    answer,
    plex_rows,
)

type Plex = Scripted[PlexProvider]

_DETAILS = re.compile(r"/library/metadata/([\w,]+)")


def _library(
    plex: Plex,
    *,
    movies: list[dict[str, Any]] | None = None,
    shows: list[dict[str, Any]] | None = None,
    details: list[dict[str, Any]] | None = None,
    episodes: dict[str, Answer] | None = None,
) -> None:
    """Have Plex hold *movies* in library 1 and *shows* in library 2.

    *details* are the titles' full metadata, which default to the listed rows.
    *episodes* answers a listing of the shows by a filter on their episodes.
    """
    movies, shows = movies or [], shows or []
    full = {
        str(row["ratingKey"]): row
        for row in (details if details is not None else [*movies, *shows])
    }

    def listed(request: httpx2.Request) -> httpx2.Response:
        params = request.url.params
        filters = [name for name in params if name.startswith("episode.")]
        if filters:
            return (episodes or {}).get(filters[0], plex_rows())(request)
        # Listed by episodes, those partly played name their shows.
        if params.get("type") == "4":
            return (episodes or {}).get("inProgress", plex_rows())(request)
        return plex_rows(*shows)(request)

    def fallback(request: httpx2.Request) -> httpx2.Response:
        path = plex.path(request)
        if path.startswith("/library/sections/2/"):
            return plex_rows(key="Directory")(request)
        match = _DETAILS.fullmatch(path)
        if match is None:
            return httpx2.Response(404)
        rows = [full[key] for key in match[1].split(",") if key in full]
        return plex_rows(*rows)(request)

    plex.routes |= {
        "/library/sections/all": plex_rows(
            {"key": "1", "type": "movie", "title": "Movies"},
            {"key": "2", "type": "show"},
            {"key": "3", "type": "artist", "title": "Music"},
            key="Directory",
        ),
        "/library/sections/1/all": plex_rows(*movies),
        "/library/sections/2/all": listed,
        "*": fallback,
    }


def _show(key: str, *seasons: dict[str, Any], **fields: Any) -> dict[str, Any]:
    """A show's full metadata, with the seasons it says it has."""
    rows = [{"ratingKey": f"{key}{n}", **season} for n, season in enumerate(seasons)]
    return {
        "ratingKey": key,
        "title": key,
        "childCount": len(rows),
        "Children": {"size": len(rows), "Metadata": rows},
        **fields,
    }


async def test_a_movie_is_read_from_its_full_metadata(plex: Plex) -> None:
    alien = {
        "ratingKey": "10",
        "title": "Alien",
        "year": 1979,
        "Guid": [{"id": "tmdb://348"}, {"id": "imdb://tt0078748"}, {}],
        "thumb": "/library/metadata/10/thumb/1",
        "art": f"{URL}/art.jpg?X-Plex-Token=secret",
        "Director": [{"tag": "Ridley Scott"}, {"tag": "Second Unit"}],
        "Producer": [{"tag": "Walter Hill"}],
        "Genre": [{"tag": "Drama"}, {"tag": "Horror"}],
        "Label": [{"tag": "Requests"}],
        "studio": "",
        "Media": [{"Part": [{"file": "/movies/Alien (1979)/alien.mkv"}]}],
    }
    odd = {"ratingKey": "11", "title": "Odd art", "thumb": "relative.jpg"}
    # A section's listing shortens the tags.
    listed = [{**alien, "Genre": [{"tag": "Drama"}], "Producer": []}, odd]
    _library(plex, movies=listed, details=[alien, odd])

    movie, other = await plex.listing()

    assert (movie.id, movie.library_id, movie.media_type) == (
        "10",
        "1:1",
        MediaType.MOVIE,
    )
    assert movie.guids == {"tmdb": "348", "imdb": "tt0078748"}
    assert movie.poster_url == f"{URL}/library/metadata/10/thumb/1"
    assert movie.background_url == f"{URL}/art.jpg"
    assert movie.folder_path == "/movies/Alien (1979)"
    assert movie.credits[TermKind.DIRECTOR] == ("Ridley Scott", "Second Unit")
    assert movie.credits[TermKind.PRODUCER] == ("Walter Hill",)
    assert (movie.genres, movie.labels) == (("Drama", "Horror"), ("Requests",))
    assert movie.studio is None
    assert (other.poster_url, other.background_url, other.folder_path) == (None,) * 3
    assert await plex.provider.get_credits(["10"]) == {}


async def test_shows_are_read_with_their_folders_and_numbered_seasons(
    plex: Plex,
) -> None:
    seasons = (
        {"index": 2, "title": "Season 2", "leafCount": 1},
        {"index": 1, "leafCount": 3},
        {"index": 0, "title": "Specials", "leafCount": 2},
        {"title": "Unnumbered", "leafCount": 1},
    )
    arcane = _show("20", *seasons, Location=[{"path": "/shows/Arcane"}])
    counts = {"leafCount": 4, "viewedLeafCount": 2}
    midway, empty = _show("21", **counts), _show("22")
    _library(
        plex,
        movies=[{"ratingKey": "10", "title": "Movie"}],
        shows=[{"ratingKey": key, "title": key} for key in ("20", "21", "22")],
        details=[{"ratingKey": "10"}, arcane, midway, empty],
        episodes={
            "inProgress": plex_rows({"ratingKey": "e", "grandparentRatingKey": "21"})
        },
    )

    _, show, started, bare = await plex.listing()

    assert show.folder_path == "/shows/Arcane"
    assert [(s.num, s.title, s.episode_count) for s in show.seasons] == [
        (0, "Specials", 2),
        (1, None, 3),
        (2, "Season 2", 1),
    ]
    assert [item.in_progress for item in (show, started, bare)] == [False, True, False]
    # Plex names nothing its episodes hold, while no episode says nothing.
    assert (started.streams, bare.streams) == (StreamMetadata(), None)
    assert (bare.folder_path, bare.seasons) == (None, [])
    # One request reads a page of titles, and only shows come with seasons.
    assert [
        (plex.path(request), request.url.params.get("includeChildren"))
        for request in plex.requests
        if plex.path(request).startswith("/library/metadata/")
    ] == [
        ("/library/metadata/10", None),
        ("/library/metadata/20,21,22", "1"),
    ]


async def test_a_poll_reads_the_details_of_changed_titles_only(plex: Plex) -> None:
    listed = [
        {"ratingKey": "20", "addedAt": 1_000, "updatedAt": 3_000},
        {"ratingKey": "21", "addedAt": 1_000},
    ]
    _library(
        plex,
        movies=[{"ratingKey": "10", "addedAt": 1_000}],
        shows=listed,
        details=[_show("20")],
    )
    since = datetime.fromtimestamp(2_000, UTC)

    pages = plex.provider.iter_items_since(since)

    assert [[item.id for item in page] async for page in pages] == [["20"]]


@pytest.mark.parametrize(
    ("details", "message"),
    [
        ([], "did not return a listed item"),
        ([{**_show("20"), "childCount": 2}], "incomplete season list"),
        ([_show("20", {"index": 1})], "season without its episode count"),
        ([_show("20", {"index": 1}, {"index": 2})], "too many seasons"),
    ],
)
async def test_an_incomplete_show_fails_the_listing(
    plex: Plex,
    monkeypatch: pytest.MonkeyPatch,
    details: list[dict[str, Any]],
    message: str,
) -> None:
    monkeypatch.setattr(provider_module, "MAX_SEASONS_PER_SHOW", 1)
    _library(plex, shows=[{"ratingKey": "20"}], details=details)

    with pytest.raises(MediaServerError, match=message):
        await plex.listing()


async def test_a_movies_files_say_what_their_streams_are(plex: Plex) -> None:
    video = {
        "streamType": 1,
        "codec": "hevc",
        "colorTrc": "smpte2084",
        "displayTitle": "4K DoVi (HEVC Main 10)",
    }
    atmos = {
        "streamType": 2,
        "codec": "truehd",
        "profile": "Dolby Atmos",
        "language": "English",
        "languageCode": "eng",
        "audioChannelLayout": "7.1",
    }
    subtitle = {
        "streamType": 3,
        "codec": "hdmv_pgs_subtitle",
        "language": "French",
        "languageCode": "fre",
    }
    streams = [video, atmos, {"streamType": 2, "codec": "dca", "channels": 6}, subtitle]
    versions = [
        {
            "bitrate": 24500,
            "videoResolution": "4k",
            "audioCodec": "dca-ma",
            "Part": [{"file": "/Dune.mkv", "size": 12_500_000_000, "Stream": streams}],
        },
        {"bitrate": 8000, "videoResolution": "1080"},
    ]
    # Plex names codecs and profiles on a version as well as on its streams.
    silent = [{"streamType": n} for n in (2, 3, 4)]
    titled = [{"streamType": 1, "displayTitle": name} for name in ("HDR10+", "SDR")]
    named = {
        "videoCodec": "hevc",
        "videoProfile": "DoVi P8",
        "audioProfile": "Dolby Atmos",
        "Part": [{"file": "/m/Tron.mkv", "Stream": titled + silent}],
    }
    _library(
        plex,
        movies=[
            {"ratingKey": "10", "Media": versions},
            {"ratingKey": "11", "Media": [named]},
        ],
    )

    assert [item.streams for item in await plex.listing()] == [
        StreamMetadata(
            terms={
                TermKind.RESOLUTION: {"4k", "1080"},
                TermKind.VIDEO_CODEC: {"HEVC"},
                TermKind.AUDIO_CODEC: {"DTS", "TrueHD"},
                TermKind.AUDIO_LANGUAGE: {"English"},
                TermKind.AUDIO_LAYOUT: {"7.1"},
                TermKind.SUBTITLE_CODEC: {"PGS"},
                TermKind.SUBTITLE_LANGUAGE: {"French"},
            },
            hdr=True,
            dolby_vision=True,
            atmos=True,
            file_size_bytes=12_500_000_000,
            bitrate_kbps=24500,
        ),
        StreamMetadata(
            terms={TermKind.VIDEO_CODEC: {"HEVC"}},
            hdr=True,
            dolby_vision=True,
            hdr10_plus=True,
            atmos=True,
        ),
    ]


async def test_a_show_holds_the_streams_plex_finds_among_its_episodes(
    plex: Plex,
) -> None:
    def shows(*keys: str) -> Answer:
        return plex_rows(*({"ratingKey": key} for key in keys))

    _library(
        plex,
        shows=[{"ratingKey": key} for key in ("20", "21", "22")],
        details=[_show(key) for key in ("20", "21", "22")],
        episodes={
            "episode.resolution": shows("20"),
            "episode.audioLanguage": shows("20"),
            "episode.dovi": shows("20"),
            "episode.hdr10plus": shows("21"),
            "episode.hdr": shows("22"),
            "episode.atmos": shows("22"),
        },
    )
    plex.routes |= {
        "/library/sections/2/resolution": plex_rows(
            {"key": "4k", "title": "4K"},
            {"key": "720", "title": "720p"},
            key="Directory",
        ),
        # A server set to German names it in German; the code names it alike.
        "/library/sections/2/audioLanguage": plex_rows(
            {"key": "eng", "title": "Englisch"}, key="Directory"
        ),
        "/library/sections/2/subtitleCodec": plex_rows(
            {"key": "ass", "title": "ass"}, key="Directory"
        ),
    }

    assert [item.streams for item in await plex.listing("1:2")] == [
        StreamMetadata(
            terms={
                TermKind.RESOLUTION: {"4k", "720"},
                TermKind.AUDIO_LANGUAGE: {"English"},
            },
            hdr=True,
            dolby_vision=True,
        ),
        StreamMetadata(hdr=True, hdr10_plus=True),
        StreamMetadata(hdr=True, atmos=True),
    ]


async def test_every_page_of_the_shows_a_stream_picks_is_read(
    plex: Plex, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("overture.media_servers.plex.filters._KEYS_PAGE_SIZE", 2)
    keys = ("20", "21", "22")

    def in_hdr(request: httpx2.Request) -> httpx2.Response:
        params = request.url.params
        start, size = (
            int(params[f"X-Plex-Container-{name}"]) for name in ("Start", "Size")
        )
        rows = [{"ratingKey": key} for key in keys[start : start + size]]
        container = {"size": len(rows), "totalSize": len(keys), "Metadata": rows}
        return answer({"MediaContainer": container})(request)

    _library(
        plex,
        shows=[{"ratingKey": key} for key in keys],
        details=[_show(key) for key in keys],
        episodes={"episode.hdr": in_hdr},
    )

    listed = await plex.listing("1:2")

    assert [item.streams for item in listed] == [StreamMetadata(hdr=True)] * 3


async def test_a_season_is_found_by_its_number(plex: Plex) -> None:
    plex.routes["/library/metadata/20/children"] = plex_rows(
        {"ratingKey": "21", "index": 0}, {"ratingKey": "22", "index": 1}
    )

    assert await plex.provider.find_season_id("20", 1) == "22"
    assert await plex.provider.find_season_id("20", 7) is None


async def test_links_open_the_server_in_plexs_web_app(plex: Plex) -> None:
    links = await plex.provider.web_links()

    server = "https://app.plex.tv/desktop/#!/server/machine/details"
    assert links.item == f"{server}?key=%2Flibrary%2Fmetadata%2F{{id}}"
    assert links.collection == f"{server}?key=%2Flibrary%2Fcollections%2F{{id}}"


async def test_sized_art_goes_through_the_transcoder_in_the_slot_shape(
    plex: Plex,
) -> None:
    provider = plex.provider

    original = await provider.item_image_url("10", ArtType.POSTER, None)
    background = await provider.item_image_url(
        "10", ArtType.BACKGROUND, ImageSize.DISPLAY
    )

    assert original == f"{URL}/library/metadata/10/thumb"
    url = httpx2.URL(background)
    assert url.path == "/reverse/photo/:/transcode"
    assert url.params["url"] == "/library/metadata/10/art"
    width, height = int(url.params["width"]), int(url.params["height"])
    assert height == width * 9 // 16


@pytest.mark.parametrize(
    ("shown", "url"),
    [
        ({"thumb": "/library/metadata/10/thumb/1"}, "/library/metadata/10/thumb/1"),
        ({"thumb": "https://images.test/a.jpg"}, "https://images.test/a.jpg"),
        ({}, None),
    ],
)
async def test_the_image_an_item_shows_is_named_with_its_version(
    plex: Plex, shown: dict[str, Any], url: str | None
) -> None:
    plex.routes["/library/metadata/10"] = plex_rows(
        {"ratingKey": "10", "art": "/library/metadata/10/art/2", **shown}
    )
    provider = plex.provider

    if url and url.startswith("/"):
        url = f"{URL}{url}"
    assert await provider.current_image_url("10", ArtType.POSTER) == url
    assert await provider.current_image_url("10", ArtType.SEASON_POSTER) == url
    background = await provider.current_image_url("10", ArtType.BACKGROUND)
    assert background == f"{URL}/library/metadata/10/art/2"


@pytest.mark.parametrize(
    "thumb",
    ["ftp://plex.test/thumb", "http://user@plex.test/thumb", "https:///thumb"],
)
async def test_an_art_url_must_be_a_plain_web_address(plex: Plex, thumb: str) -> None:
    plex.routes["/library/metadata/30"] = plex_rows({"ratingKey": "30", "thumb": thumb})

    with pytest.raises(MediaServerError, match="invalid asset URL"):
        await plex.provider.current_image_url("30", ArtType.POSTER)


async def test_an_item_plays_its_theme_from_the_server(plex: Plex) -> None:
    plex.routes |= {
        "/library/metadata/10": plex_rows({"ratingKey": "10", "theme": "/t/1"}),
        "/library/metadata/11": plex_rows({"ratingKey": "11"}),
        "/library/metadata/10/theme": answer(),
    }
    provider = plex.provider

    assert await provider.get_theme_songs("10") == [
        ServerTheme(id="/t/1", url=f"{URL}/library/metadata/10/theme")
    ]
    assert await provider.get_theme_songs("11") == []
    await provider.delete_theme("10", "/t/1")
    assert plex.writes == [("DELETE", "/library/metadata/10/theme")]


async def test_a_deleted_image_is_unlocked_for_the_next_refresh(plex: Plex) -> None:
    plex.routes["*"] = answer()

    await plex.provider.delete_art("10", ArtType.POSTER)

    assert plex.writes == [
        ("DELETE", "/library/metadata/10/thumb"),
        ("PUT", "/library/metadata/10"),
    ]
    assert dict(plex.requests[-1].url.params) == {"thumb.locked": "0"}


async def test_a_refresh_reads_posters_then_unlocks_only_the_fields_replaced(
    plex: Plex,
) -> None:
    # A listing Plex has no candidates for answers 404; the refresh still runs.
    plex.routes |= {"*": answer(), "/library/metadata/9/posters": answer(status=404)}
    provider = plex.provider

    await provider.refresh_item("7", unlock={ServerAsset.SEASON_POSTER})
    await provider.refresh_item("8", unlock={ServerAsset.BACKGROUND, ServerAsset.THEME})
    await provider.refresh_item("9", unlock=())

    assert [
        (request.method, plex.path(request), dict(request.url.params))
        for request in plex.requests
    ] == [
        ("GET", "/library/metadata/7/posters", {}),
        ("PUT", "/library/metadata/7", {"thumb.locked": "0"}),
        ("PUT", "/library/metadata/7/refresh", {}),
        ("GET", "/library/metadata/8/posters", {}),
        ("PUT", "/library/metadata/8", {"art.locked": "0", "theme.locked": "0"}),
        ("PUT", "/library/metadata/8/refresh", {}),
        ("GET", "/library/metadata/9/posters", {}),
        ("PUT", "/library/metadata/9/refresh", {}),
    ]


async def test_only_public_artwork_is_offered_each_image_once(
    plex: Plex, monkeypatch: pytest.MonkeyPatch
) -> None:
    local = "/library/metadata/1/thumb/2"
    external = "https://public.test/art.jpg"
    keys = [
        *(local, local, external, external, f"{URL}{local}"),
        "https://unverified.plex.direct/art.jpg",
        "http://127.0.0.1/art.jpg",
        "https://private.test/art.jpg",
    ]
    plex.routes["/library/metadata/1/posters"] = plex_rows(
        *({"key": key} for key in keys), {"width": 1, "height": 1}
    )
    measured: list[str] = []

    async def sniff(url: str, http: httpx2.AsyncClient, **_: object) -> tuple[int, int]:
        assert TOKEN not in http.headers.values()
        measured.append(url)
        return 100, 150

    monkeypatch.setattr(provider_module, "sniff_image_size", sniff)

    [found] = await plex.provider.get_art_candidates("1", ArtType.POSTER)

    assert (found.url, found.width, found.height) == (external, 100, 150)
    assert measured == [external]


async def test_a_candidate_plex_gives_the_size_of_is_not_measured(plex: Plex) -> None:
    art = {"key": "https://public.test/a.jpg", "width": 200, "height": 300}
    plex.routes["/library/metadata/1/posters"] = plex_rows(art)

    [found] = await plex.provider.get_art_candidates("1", ArtType.POSTER)

    assert (found.width, found.height) == (200, 300)


async def test_a_candidate_that_cannot_be_measured_is_still_offered(
    plex: Plex, monkeypatch: pytest.MonkeyPatch
) -> None:
    url = "https://public.test/a.jpg"
    plex.routes["/library/metadata/1/posters"] = plex_rows({"key": url})

    async def sniff(*_args: object, **_kwargs: object) -> tuple[int, int]:
        raise RateLimitedError("public.test is rate limiting requests")

    monkeypatch.setattr(provider_module, "sniff_image_size", sniff)

    [found] = await plex.provider.get_art_candidates("1", ArtType.POSTER)

    assert (found.url, found.width, found.height) == (url, 0, 0)


async def test_candidates_are_measured_a_few_at_a_time_over_one_client(
    plex: Plex, monkeypatch: pytest.MonkeyPatch
) -> None:
    rows: list[dict[str, Any]] = [
        {"key": f"https://public.test/{index}.jpg"} for index in range(20)
    ]
    # Plex gave this one's size, so it is not measured.
    rows.append({"key": "https://public.test/known.jpg", "width": 100, "height": 150})
    for item in ("1", "2"):
        plex.routes[f"/library/metadata/{item}/posters"] = plex_rows(*rows)
    clients: list[httpx2.AsyncClient] = []
    active = peak = 0

    async def sniff(url: str, http: httpx2.AsyncClient, **_: object) -> tuple[int, int]:
        nonlocal active, peak
        assert not url.endswith("known.jpg")
        clients.append(http)
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0)
        active -= 1
        return 100, 150

    monkeypatch.setattr(provider_module, "sniff_image_size", sniff)
    provider = plex.provider

    found = await provider.get_art_candidates("1", ArtType.POSTER)

    assert (len(found), len(clients)) == (21, 20)
    assert 1 < peak <= 16
    assert await provider.get_art_candidates("1", ArtType.POSTER) == found
    assert len(clients) == 20
    await provider.get_art_candidates("2", ArtType.POSTER)
    assert len(clients) == 40
    assert all(http is clients[0] for http in clients)
