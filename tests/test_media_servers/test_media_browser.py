"""Adapting Jellyfin and Emby to the shared contract; both speak one API."""

lazy from datetime import UTC, date, datetime
lazy from typing import Any, cast

lazy import httpx2
lazy import pytest

lazy from overture.domain import (
    CREDIT_KINDS,
    ArtType,
    ImageSize,
    ServerAsset,
    ServerType,
    TermKind,
)
lazy from overture.media_servers.adapters import (
    MAX_SEASONS_PER_SHOW,
    ServerTheme,
    StreamMetadata,
)
lazy from overture.media_servers.errors import MediaServerError
lazy from overture.media_servers.jellyfin.provider import (
    JellyfinProvider,
    file_streams,
)
lazy from overture.media_servers.wire import MediaBrowserItem
lazy from tests.helpers.scripted_servers import Scripted, answer, items, query

type MediaBrowser = Scripted[JellyfinProvider]


def _library(server: MediaBrowser, **held: list[dict[str, Any]]) -> None:
    """Have the server hold these rows by item type, movies and shows apart.

    A title without an ``Etag`` is given one.
    """
    folders = [
        {"ItemId": "movies", "Name": "Movies", "CollectionType": "movies"},
        {"ItemId": "shows", "Name": "Shows", "CollectionType": "tvshows"},
    ]
    titles = [*held.get("Movie", []), *held.get("Series", [])]
    for title in titles:
        title.setdefault("Etag", "v1")

    def listed(request: httpx2.Request) -> httpx2.Response:
        asked = query(request)
        if ids := asked.get("ids"):
            return items(*(row for row in titles if row["Id"] in ids.split(",")))(
                request
            )
        parent = asked.get("parentId", "")
        rows = held.get(asked["includeItemTypes"], [])
        if parent not in {"", "movies", "shows"}:
            rows = [row for row in rows if row.get("SeriesId") == parent]
        return items(*rows)(request)

    server.routes |= {
        "/Library/VirtualFolders": answer(folders),
        "/Library/VirtualFolders/Query": items(*folders),
        "/Items": listed,
    }


def _asked(server: MediaBrowser, item_type: str) -> list[dict[str, str]]:
    """What each listing of an item type asked for."""
    return [
        asked
        for request in server.requests
        if (asked := query(request)).get("includeItemTypes") == item_type
    ]


async def test_titles_are_listed_with_their_seasons_and_streams(
    media_browser: MediaBrowser,
) -> None:
    server = media_browser
    movie: dict[str, Any] = {
        "Id": "m1",
        "Name": "Movie",
        "ProductionYear": 1982,
        "Path": "/movies/Movie/Movie.mkv",
        "IsFolder": False,
        "ImageTags": {"Primary": "poster"},
        "BackdropImageTags": ["back"],
        "ProviderIds": {"Tmdb": "1"},
        "ProductionLocations": ["United States of America"],
        "MediaSources": [{}],
        "Width": 3840,
        # Emby lists the Tags field as TagItems.
        **({"TagItems": [{"Name": "Kids", "Id": 7}]} if _emby(server) else {}),
    }
    video = {"Type": "Video", "Codec": "hevc", "VideoRangeType": "HDR10Plus"}
    episode: dict[str, Any] = {"SeriesId": "s", "SeasonId": "s1", "MediaSources": [{}]}
    _library(
        server,
        Movie=[movie],
        Series=[{"Id": "s", "Name": "Show", "Path": "/shows/Show"}],
        Season=[
            {"Id": "s0", "SeriesId": "s", "IndexNumber": 0, "Name": "Specials"},
            {"Id": "s1", "SeriesId": "s", "IndexNumber": 1},
        ],
        Episode=[
            {
                **episode,
                "Id": "e1",
                "Width": 1920,
                "MediaSources": [{"Size": 5, "MediaStreams": [video]}],
            },
            {**episode, "Id": "e2", "Width": 640},
            {"Id": "stray", "SeriesId": "s"},
            # A server can list missing and unaired episodes, which hold no file.
            {**episode, "Id": "e3", "SeasonId": "s0", "LocationType": "Virtual"},
        ],
    )

    film, show = await server.listing()

    images = f"{server.base}/Items/m1/Images"
    tag = "Tag" if _emby(server) else "tag"
    assert (film.id, film.library_id, film.year) == ("m1", "1:movies", 1982)
    assert film.guids == {"tmdb": "1"}
    assert film.folder_path == "/movies/Movie"
    assert film.countries == ("United States of America",)
    assert film.labels == (("Kids",) if _emby(server) else ())
    # The tag names the image shown, so a replaced one gets a new version.
    assert film.poster_url == f"{images}/Primary?{tag}=poster"
    assert film.background_url == f"{images}/Backdrop?{tag}=back"
    assert film.streams == StreamMetadata(terms={TermKind.RESOLUTION: {"4k"}})
    # The credits are read once the version says they changed.
    assert (film.credits, film.credits_etag) == ({}, "v1")
    assert (show.folder_path, show.poster_url) == ("/shows/Show", None)
    assert [(s.num, s.title, s.episode_count) for s in show.seasons] == [
        (0, "Specials", 0),
        (1, None, 2),
    ]
    assert show.streams == StreamMetadata(
        terms={
            TermKind.RESOLUTION: {"1080", "sd"},
            TermKind.VIDEO_CODEC: {"HEVC"},
        },
        hdr=True,
        hdr10_plus=True,
    )
    # One listing covers a library's seasons and one its episodes. Grouping
    # into collections would list a BoxSet in place of its titles.
    assert len(_asked(server, "Season")) == len(_asked(server, "Episode")) == 1
    [listing] = _asked(server, "Movie")
    grouping = "groupItemsIntoCollections" if _emby(server) else "collapseBoxSetItems"
    assert listing[grouping] == "false"
    # The servers leave out the fields a query does not ask for.
    assert {"Etag", "MediaSources", "Path", "ProviderIds"} <= set(
        listing["fields"].split(",")
    )


async def test_emby_is_asked_for_every_field_a_title_is_made_of(
    emby: MediaBrowser,
) -> None:
    movie = {
        "Id": "m1",
        "Name": "Movie",
        "Etag": "v1",
        "SortName": "movie",
        "ProductionYear": 1982,
        "PremiereDate": "1982-06-25T00:00:00Z",
        "DateCreated": "2026-01-01T00:00:00Z",
        "DateModified": "2026-02-01T00:00:00Z",
        "OfficialRating": "R",
        "CommunityRating": 8.1,
        "CriticRating": 84,
    }

    def listed(request: httpx2.Request) -> httpx2.Response:
        # What Emby lists unasked.
        given = {"Id", "Name", *query(request)["fields"].split(",")}
        return items({k: v for k, v in movie.items() if k in given})(request)

    _library(emby)
    emby.routes["/Items"] = listed

    [film, *_] = await emby.listing("1:movies")

    assert (film.sort_title, film.year, film.content_rating) == ("movie", 1982, "R")
    assert (film.audience_rating, film.critic_rating) == (8.1, 8.4)
    assert film.release_date == date(1982, 6, 25)
    assert film.server_added_at == datetime(2026, 1, 1, tzinfo=UTC)
    assert film.server_updated_at == datetime(2026, 2, 1, tzinfo=UTC)


def _emby(server: MediaBrowser) -> bool:
    return server.kind is ServerType.EMBY


async def test_a_number_two_seasons_share_is_one_season(
    media_browser: MediaBrowser,
) -> None:
    seasons = [
        {"Id": "empty", "IndexNumber": 1},
        {"Id": "s1", "IndexNumber": 1, "Name": "Season 1"},
        {"Id": "s2", "IndexNumber": 2},
        {"Id": "stray", "IndexNumber": 1},
        {"Id": "unknown", "Name": "Season Unknown"},
    ]
    counts = {"s1": 3, "s2": 1, "stray": 1, "unknown": 1}
    _library(
        media_browser,
        Series=[{"Id": "s"}],
        Season=[{"SeriesId": "s", **season} for season in seasons],
        Episode=[
            {"Id": f"{season}e{n}", "SeriesId": "s", "SeasonId": season}
            for season, count in counts.items()
            for n in range(count)
        ],
    )

    [show] = await media_browser.listing()

    assert [
        (s.num, s.title, s.episode_count, s.server_item_id) for s in show.seasons
    ] == [(1, "Season 1", 4, "s1"), (2, None, 1, "s2")]


async def test_no_episodes_are_asked_for_where_no_show_has_seasons(
    media_browser: MediaBrowser,
) -> None:
    _library(media_browser, Series=[{"Id": "s"}])

    [show] = await media_browser.listing()

    assert (show.seasons, _asked(media_browser, "Episode")) == ([], [])


async def test_a_poll_reads_seasons_of_changed_shows_only(
    media_browser: MediaBrowser,
) -> None:
    added = {"DateCreated": "2026-01-01T00:00:00Z"}
    changed = {**added, "DateLastMediaAdded": "2026-03-01T00:00:00Z"}
    _library(
        media_browser,
        Movie=[{"Id": "m1", **added}],
        Series=[{"Id": "old", **added}, {"Id": "new", **changed}],
        Season=[
            {"Id": f"{show}1", "SeriesId": show, "IndexNumber": 1}
            for show in ("old", "new")
        ],
    )
    since = datetime(2026, 2, 1, tzinfo=UTC)

    pages = [page async for page in media_browser.provider.iter_items_since(since)]

    # A page without a changed title is not yielded.
    assert [[item.id for item in page] for page in pages] == [["new"]]
    assert [season.server_item_id for season in pages[0][0].seasons] == ["new1"]
    assert [asked["parentId"] for asked in _asked(media_browser, "Season")] == ["new"]


_SEASON = {"Id": "s1", "SeriesId": "s"}


@pytest.mark.parametrize(
    ("held", "reason"),
    [
        ({"Season": [{"Id": "s1"}]}, "invalid season listing"),
        (
            {
                "Season": [
                    {**_SEASON, "Id": str(n)} for n in range(MAX_SEASONS_PER_SHOW + 1)
                ]
            },
            "too many seasons",
        ),
        ({"Movie": [{"Id": "m1", "Etag": None}]}, "without an Etag"),
    ],
)
async def test_a_listing_that_cannot_be_right_fails_the_sync(
    media_browser: MediaBrowser, held: dict[str, Any], reason: str
) -> None:
    _library(media_browser, Series=[{"Id": "s"}], **held)

    with pytest.raises(MediaServerError, match=reason):
        await media_browser.listing()


async def test_library_ids_must_be_unique(jellyfin: MediaBrowser) -> None:
    jellyfin.routes["/Library/VirtualFolders"] = answer([{"ItemId": "1"}] * 2)

    with pytest.raises(MediaServerError, match="duplicate library IDs"):
        await jellyfin.provider.get_sections()


async def test_credits_are_read_for_few_titles_at_a_time_and_waited_for(
    media_browser: MediaBrowser,
) -> None:
    people = [
        {"Name": "Jonathan Pryce", "Type": "Actor"},
        {"Name": "Terry Gilliam", "Type": "Director"},
        {"Name": "Terry Jones", "Type": "Director"},
        {"Name": "Tom Stoppard", "Type": "Writer"},
        {"Name": "Arnon Milchan", "Type": "Producer"},
        {"Type": "Actor"},
    ]
    ids = [f"{index:032x}" for index in range(60)]
    rows: list[dict[str, Any]] = [{"Id": key} for key in ids]
    rows[0]["People"] = people
    _library(media_browser, Movie=rows)

    credited = await media_browser.provider.get_credits(ids)

    assert list(credited) == ids
    assert credited[ids[0]] == {
        TermKind.DIRECTOR: ("Terry Gilliam", "Terry Jones"),
        TermKind.ACTOR: ("Jonathan Pryce",),
        TermKind.WRITER: ("Tom Stoppard",),
        TermKind.PRODUCER: ("Arnon Milchan",),
    }
    assert credited[ids[1]] == dict.fromkeys(CREDIT_KINDS, ())
    asked = [query(request) for request in media_browser.requests]
    assert [len(each["ids"].split(",")) for each in asked] == [25, 25, 10]
    assert {each["fields"] for each in asked} == {"People"}
    assert {
        request.extensions["timeout"]["read"] for request in media_browser.requests
    } == {100}


async def test_a_season_is_found_by_its_number(media_browser: MediaBrowser) -> None:
    media_browser.routes["/Shows/show/Seasons"] = items(
        {"Id": "s0", "IndexNumber": 0}, {"Id": "s1", "IndexNumber": 1}
    )
    provider = media_browser.provider

    assert await provider.find_season_id("show", 1) == "s1"
    assert await provider.find_season_id("show", 2) is None


@pytest.mark.parametrize("answered", [[], [{"Id": "other"}]])
async def test_an_item_is_the_one_asked_for_or_an_error(
    media_browser: MediaBrowser, answered: list[dict[str, Any]]
) -> None:
    media_browser.routes["/Items"] = items(*answered)

    with pytest.raises(MediaServerError, match="did not return item 7"):
        await media_browser.provider.refresh_item("7", unlock={ServerAsset.BACKGROUND})


async def test_links_open_the_servers_own_web_app(media_browser: MediaBrowser) -> None:
    link = {
        ServerType.JELLYFIN: "details?id={id}",
        ServerType.EMBY: "item?id={id}&serverId=machine",
    }[media_browser.kind]

    links = await media_browser.provider.web_links()

    web = media_browser.base.removesuffix("/emby")
    assert links.item == links.collection == f"{web}/web/index.html#!/{link}"


async def test_images_are_asked_for_at_a_width_only_when_sized(
    media_browser: MediaBrowser,
) -> None:
    provider = media_browser.provider
    images = f"{media_browser.base}/Items/7/Images"

    original = await provider.item_image_url("7", ArtType.BACKGROUND, None)
    display = await provider.item_image_url("7", ArtType.POSTER, ImageSize.DISPLAY)
    shown = await provider.collection_image_url(
        "7", ArtType.POSTER, None, current_url="ignored"
    )

    assert (original, shown) == (f"{images}/Backdrop", f"{images}/Primary")
    sized = {"maxwidth": "400", "quality": "90"}
    asked = httpx2.URL(display).params
    assert {name.lower(): value for name, value in asked.items()} == sized


async def test_the_image_an_item_shows_is_named_by_its_tag(
    media_browser: MediaBrowser,
) -> None:
    _library(
        media_browser,
        Movie=[
            {"Id": "m1", "ImageTags": {"Primary": "a"}, "BackdropImageTags": ["b"]},
            {"Id": "m2"},
        ],
    )
    provider = media_browser.provider
    tag = "Tag" if _emby(media_browser) else "tag"

    shown = [
        await provider.current_image_url(item, art_type)
        for item in ("m1", "m2", "gone")
        for art_type in (ArtType.POSTER, ArtType.BACKGROUND)
    ]

    images = f"{media_browser.base}/Items/m1/Images"
    assert shown == [
        f"{images}/Primary?{tag}=a",
        f"{images}/Backdrop?{tag}=b",
        *[None] * 4,
    ]


async def test_offered_artwork_leaves_out_images_without_a_usable_address(
    media_browser: MediaBrowser,
) -> None:
    images = [
        {"Url": "http://images.test:99999/a.jpg"},
        {"Url": "https://images.test/b.jpg", "Width": 100, "Height": 150},
        {"Url": "https://images.test/b.jpg"},
    ]
    media_browser.routes["/Items/m1/RemoteImages"] = answer(
        {"Images": images, "TotalRecordCount": 3}
    )

    [found] = await media_browser.provider.get_art_candidates("m1", ArtType.POSTER)

    assert (found.url, found.width) == ("https://images.test/b.jpg", 100)


async def test_theme_songs_are_items_of_their_own(media_browser: MediaBrowser) -> None:
    _library(media_browser, Movie=[{"Id": "song", "RunTimeTicks": 30_000_000}])
    media_browser.routes |= {
        "/Items/m1/ThemeSongs": items(
            {"Id": "song"},
            {"Id": "timed", "Path": "/m/theme.mp3", "RunTimeTicks": 50_000_000},
        ),
        "/Items/song": answer(status=204),
    }
    provider = media_browser.provider

    assert await provider.get_theme_songs("m1") == [
        ServerTheme("song", duration=3),
        ServerTheme("timed", path="/m/theme.mp3", duration=5),
    ]
    await provider.delete_theme("m1", None)
    await provider.delete_theme("m1", "song")

    assert media_browser.writes == [("DELETE", "/Items/song")]
    # Emby leaves the file path out unless it is asked for.
    [listing, *_] = media_browser.requests
    assert query(listing).get("fields") == ("Path" if _emby(media_browser) else None)


async def test_an_image_already_gone_counts_as_deleted(
    media_browser: MediaBrowser,
) -> None:
    await media_browser.provider.delete_art("m1", ArtType.POSTER)

    assert media_browser.writes == [("DELETE", "/Items/m1/Images/Primary")]


@pytest.mark.parametrize("path", ["/movies/Film/Film.mkv", None])
async def test_a_refresh_drops_downloaded_backdrops_for_a_new_background(
    media_browser: MediaBrowser, path: str | None
) -> None:
    server = media_browser
    _library(server, Movie=[{"Id": "7", "IsFolder": False, "Path": path}])
    metadata = "/config/metadata/7"
    server.routes |= {
        "*": answer(status=204),
        "/Items/7/Images": answer(
            [
                {"ImageType": "Primary", "Path": f"{metadata}/poster.jpg"},
                {"ImageType": "Backdrop", "ImageIndex": 0, "Path": f"{metadata}/b.jpg"},
                {
                    "ImageType": "Backdrop",
                    "ImageIndex": 1,
                    "Path": "/movies/Film/fanart.jpg",
                },
                {"ImageType": "Backdrop", "ImageIndex": 2, "Path": f"{metadata}/c.jpg"},
            ]
        ),
    }

    await server.provider.refresh_item("7", unlock={ServerAsset.POSTER})
    await server.provider.refresh_item("7", unlock={ServerAsset.BACKGROUND})

    # The backdrop beside the media stays; the downloaded ones go, last first.
    # Where the media is unknown, none can be told to be a downloaded one.
    dropped = [
        ("DELETE", "/Items/7/Images/Backdrop/2"),
        ("DELETE", "/Items/7/Images/Backdrop/0"),
    ]
    refresh = ("POST", "/Items/7/Refresh")
    assert server.writes == [refresh, *(dropped if path else []), refresh]


def _streams(*sources: dict[str, Any], **fields: object) -> StreamMetadata | None:
    return file_streams(
        cast("MediaBrowserItem", {"Id": "m1", "MediaSources": sources, **fields})
    )


def test_streams_that_say_nothing_record_nothing() -> None:
    silent = [{"Type": "Video", "VideoRange": "SDR"}, {"Type": "Audio"}]
    silent += [{"Type": "Subtitle"}, {"Type": "EmbeddedImage"}, {}]

    assert _streams() is None
    assert _streams({}, {"MediaStreams": silent}) == StreamMetadata()


def test_streams_name_their_codecs_languages_and_layouts() -> None:
    audio = {
        "Type": "Audio",
        "Codec": "eac3",
        "Language": "eng",
        "Channels": 6,
        "AudioSpatialFormat": "DolbyAtmos",
    }
    subtitle = {"Type": "Subtitle", "Codec": "ass", "Language": "fre"}

    assert _streams(
        {"Size": 5, "Bitrate": 9_000_000, "MediaStreams": [audio]},
        {"Size": 7, "MediaStreams": [{"Type": "Video", "Codec": "hevc"}]},
        {"MediaStreams": [subtitle]},
        Width=1920,
    ) == StreamMetadata(
        terms={
            TermKind.RESOLUTION: {"1080"},
            TermKind.VIDEO_CODEC: {"HEVC"},
            TermKind.AUDIO_CODEC: {"EAC3"},
            TermKind.AUDIO_LANGUAGE: {"English"},
            TermKind.AUDIO_LAYOUT: {"5.1"},
            TermKind.SUBTITLE_CODEC: {"ASS"},
            TermKind.SUBTITLE_LANGUAGE: {"French"},
        },
        atmos=True,
        file_size_bytes=7,
        bitrate_kbps=9000,
    )


@pytest.mark.parametrize(
    ("video", "hdr", "dolby_vision", "hdr10_plus"),
    [
        ({"VideoRange": "SDR", "VideoRangeType": "SDR"}, False, False, False),
        ({"VideoRange": "Unknown", "VideoRangeType": "Unknown"}, False, False, False),
        ({"VideoRange": "HDR", "VideoRangeType": "HDR10"}, True, False, False),
        ({"VideoRange": "HDR", "VideoRangeType": "HLG"}, True, False, False),
        ({"VideoRangeType": "HDR10Plus"}, True, False, True),
        ({"VideoRangeType": "DOVIWithSDR"}, True, True, False),
        ({"DvProfile": 8}, True, True, False),
        ({"Hdr10PlusPresentFlag": True}, True, False, True),
        ({"ColorTransfer": "arib-std-b67"}, True, False, False),
        ({"ExtendedVideoType": "HyperLogGamma"}, True, False, False),
        ({"ExtendedVideoType": "DolbyVision"}, True, True, False),
        ({"DisplayTitle": "4K HEVC Dolby Vision"}, True, True, False),
    ],
)
def test_a_videos_labels_tell_its_dynamic_range(
    *, video: dict[str, Any], hdr: bool, dolby_vision: bool, hdr10_plus: bool
) -> None:
    streams = _streams({"MediaStreams": [{"Type": "Video", **video}]})

    assert streams == StreamMetadata(
        hdr=hdr, dolby_vision=dolby_vision, hdr10_plus=hdr10_plus
    )
