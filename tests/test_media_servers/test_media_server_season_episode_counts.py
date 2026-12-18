"""Season episode_count must come from each provider's reliable count source."""

lazy from collections import Counter
lazy from collections.abc import AsyncIterator, Callable
lazy from datetime import UTC, datetime
lazy from typing import Any

lazy import httpx2
lazy import pytest
lazy from pydantic import SecretStr

lazy from overture.catalog_contract.contract import is_array, is_object
lazy from overture.config import Settings
lazy from overture.domain import CREDIT_KINDS, ServerType, TermKind
lazy from overture.media_servers.emby import EmbyProvider
lazy from overture.media_servers.emby.client import EmbyClient
lazy from overture.media_servers.errors import MediaServerError
lazy from overture.media_servers.jellyfin.client import EpisodeTally, JellyfinClient
lazy from overture.media_servers.jellyfin.provider import JellyfinProvider
lazy from overture.media_servers.plex.client import PlexClient
lazy from overture.media_servers.plex.provider import PlexProvider
lazy from tests.helpers.http_mock import mock_client_factory
lazy from tests.helpers.media_servers import (
    TEST_SERVER_ID,
    configure,
    media_client,
    server_of,
)


def _complete_listing(response: httpx2.Response) -> httpx2.Response:
    """Give mocked item pages the total required for safe reconciliation."""
    if response.status_code != 200:
        return response
    payload: object = response.json()
    if not is_object(payload):
        return response
    container = payload.get("MediaContainer")
    if is_object(container):
        metadata = container.get("Metadata")
        if not is_array(metadata):
            return response
        container.setdefault("totalSize", len(metadata))
    elif isinstance(payload.get("Items"), list):
        payload.setdefault("TotalRecordCount", len(payload["Items"]))
    else:
        return response
    return httpx2.Response(response.status_code, json=payload, headers=response.headers)


_PLEX_SEASONS = (
    {"ratingKey": "200", "index": 2, "title": "Season 2", "leafCount": 1},
    {"ratingKey": "201", "index": 1, "title": "Season 1", "leafCount": 3},
)


def _plex_show_section(
    request: httpx2.Request, show_updated_at: int | None
) -> httpx2.Response:
    """Serve the show section: its shows, and its episodes' resolutions."""
    path, params = request.url.path, request.url.params
    if path == "/library/sections/1/all" and params.get("type") == "4":
        return httpx2.Response(200, json={"MediaContainer": {"size": 0}})
    # A show section lists its episodes' resolutions, and filters shows by them.
    if path == "/library/sections/1/resolution" and params.get("type") == "4":
        directory = [{"key": "4k", "title": "4K"}, {"key": "720", "title": "720p"}]
        return httpx2.Response(200, json={"MediaContainer": {"Directory": directory}})
    if path == "/library/sections/1/all" and "episode.resolution" in params:
        assert params.get("type") == "2"
        return httpx2.Response(
            200, json={"MediaContainer": {"Metadata": [{"ratingKey": "100"}]}}
        )
    if path.startswith("/library/sections/1/") and params.get("type") == "4":
        return httpx2.Response(200, json={"MediaContainer": {"Directory": []}})
    if path == "/library/sections/1/all" and any(
        key.startswith("episode.") for key in params
    ):
        assert params.get("type") == "2"
        return httpx2.Response(200, json={"MediaContainer": {"Metadata": []}})
    assert path == "/library/sections/1/all"
    shows: list[dict[str, Any]] = [
        {
            "ratingKey": "100",
            "title": "Show",
            "Guid": [],
            "addedAt": 1_000,
            "updatedAt": show_updated_at,
        },
        {"ratingKey": "101", "title": "Empty", "addedAt": 1_000},
    ]
    return httpx2.Response(200, json={"MediaContainer": {"Metadata": shows}})


def _plex_handler(
    *,
    show_updated_at: int | None = None,
    child_count: int = 2,
    seasons: tuple[dict[str, Any], ...] = _PLEX_SEASONS,
) -> Callable[[httpx2.Request], httpx2.Response]:
    """Serve one movie section and one show section; details come in batch."""

    def show_details(key: str) -> dict[str, Any]:
        if key == "101":
            return {"ratingKey": "101", "childCount": 0}
        return {
            "ratingKey": "100",
            "childCount": child_count,
            "Location": [{"path": "/media/shows/Show"}],
            "Children": {"size": len(seasons), "Metadata": list(seasons)},
        }

    movie = {
        "ratingKey": "50",
        "title": "Movie",
        "Guid": [],
        "addedAt": 1_000,
        "Media": [
            {
                "videoResolution": "1080",
                "Part": [{"file": "/media/movies/Movie/Movie.mkv"}],
            },
            {"videoResolution": "4k", "Part": [{"file": "/media/movies/4K.mkv"}]},
            {"videoResolution": "1080", "Part": [{"file": "/media/movies/Cut.mkv"}]},
        ],
    }

    def handler(request: httpx2.Request) -> httpx2.Response:
        path = request.url.path
        params = request.url.params

        if path == "/identity":
            return httpx2.Response(
                200, json={"MediaContainer": {"machineIdentifier": "m1"}}
            )
        if request.url.host == "plex.tv":
            return httpx2.Response(200, json=[])
        if path == "/library/sections/all":
            return httpx2.Response(
                200,
                json={
                    "MediaContainer": {
                        "Directory": [
                            {"key": "1", "type": "show"},
                            {"key": "2", "type": "movie"},
                        ]
                    }
                },
            )
        if path == "/library/sections/2/all":
            return httpx2.Response(200, json={"MediaContainer": {"Metadata": [movie]}})
        if path.startswith("/library/sections/1/"):
            return _plex_show_section(request, show_updated_at)
        if path == "/library/metadata/50":
            assert "includeChildren" not in params
            return httpx2.Response(200, json={"MediaContainer": {"Metadata": [movie]}})
        if path.startswith("/library/metadata/"):
            assert params.get("includeChildren") == "1"
            keys = path.removeprefix("/library/metadata/").split(",")
            return httpx2.Response(
                200,
                json={"MediaContainer": {"Metadata": [show_details(k) for k in keys]}},
            )
        return httpx2.Response(404, json={})

    return handler


def _plex_provider(
    app_config: Settings, handler: Callable[[httpx2.Request], httpx2.Response]
) -> tuple[PlexProvider, list[httpx2.Request]]:
    configure(app_config, url="http://plex.test:32400")
    configure(app_config, api_key=SecretStr("token"))
    factory, transport = mock_client_factory(
        lambda request: _complete_listing(handler(request))
    )
    provider = PlexProvider(
        server=server_of(app_config),
        server_id=TEST_SERVER_ID,
        app_config=app_config,
        client=PlexClient(
            server=server_of(app_config), app_config=app_config, client_factory=factory
        ),
    )
    return provider, transport.requests


async def test_plex_reads_show_folders_seasons_and_resolutions_once_per_page(
    *,
    app_config: Settings,
) -> None:
    provider, requests = _plex_provider(app_config, _plex_handler())
    items = [
        item async for page in provider.iter_items(["1:2", "1:1"]) for item in page
    ]

    assert [item.id for item in items] == ["50", "100", "101"]
    movie, show, empty = items
    assert movie.folder_path == "/media/movies/Movie"
    assert show.folder_path == "/media/shows/Show"
    assert [(s.num, s.episode_count, s.server_item_id) for s in show.seasons] == [
        (1, 3, "201"),
        (2, 1, "200"),
    ]
    assert empty.folder_path is None
    assert empty.seasons == []
    # A movie comes in each version's resolution, a show in its episodes'.
    assert movie.resolutions == ("1080", "4k")
    assert show.resolutions == ("4k", "720")
    assert empty.resolutions == ()
    details = [r.url.path for r in requests if r.url.path.startswith("/library/meta")]
    assert details == ["/library/metadata/50", "/library/metadata/100,101"]


async def test_plex_rejects_a_shortened_season_list(
    *,
    app_config: Settings,
) -> None:
    provider, _ = _plex_provider(app_config, _plex_handler(child_count=3))

    with pytest.raises(MediaServerError, match="incomplete season list"):
        async for _ in provider.iter_items(["1:1"]):
            pass


async def test_plex_leaves_out_seasons_without_a_number(
    *,
    app_config: Settings,
) -> None:
    seasons = (
        {"ratingKey": "200", "index": 1, "leafCount": 3},
        {"ratingKey": "201", "index": 0, "title": "Specials", "leafCount": 2},
        {"ratingKey": "202", "title": "Unnumbered", "leafCount": 1},
    )
    provider, _ = _plex_provider(
        app_config, _plex_handler(child_count=3, seasons=seasons)
    )
    items = [item async for page in provider.iter_items(["1:1"]) for item in page]

    show = next(item for item in items if item.id == "100")
    assert [(s.num, s.title, s.server_item_id) for s in show.seasons] == [
        (0, "Specials", "201"),
        (1, None, "200"),
    ]


async def test_plex_poll_reads_details_of_changed_shows_only(
    *,
    app_config: Settings,
) -> None:
    provider, requests = _plex_provider(
        app_config, _plex_handler(show_updated_at=3_000)
    )
    since = datetime.fromtimestamp(2_000, UTC)
    items = [
        item
        async for page in provider.iter_items_since(since, ["1:2", "1:1"])
        for item in page
    ]

    assert [item.id for item in items] == ["100"]
    assert [season.num for season in items[0].seasons] == [1, 2]
    assert items[0].folder_path == "/media/shows/Show"
    details = [r.url.path for r in requests if r.url.path.startswith("/library/meta")]
    assert details == ["/library/metadata/100"]


async def test_jellyfin_reads_seasons_and_episode_counts_once_per_library(
    *,
    app_config: Settings,
) -> None:
    configure(app_config, url="http://jellyfin.test")
    configure(app_config, api_key=SecretStr("token"))

    def handler(request: httpx2.Request) -> httpx2.Response:
        path = request.url.path
        params = request.url.params

        if path == "/Library/VirtualFolders":
            return httpx2.Response(
                200,
                json=[
                    {
                        "ItemId": "lib1",
                        "Name": "Shows",
                        "CollectionType": "tvshows",
                    },
                    {
                        "ItemId": "lib2",
                        "Name": "Movies",
                        "CollectionType": "movies",
                    },
                ],
            )
        if path == "/Items":
            if params.get("ids") == "movie1,movie2":
                assert params.get("fields") == "People"
                assert params.get("enableImages") == "false"
                assert params.get("enableUserData") == "false"
                return httpx2.Response(
                    200,
                    json={
                        "Items": [
                            {
                                "Id": "movie1",
                                "People": [
                                    {"Name": "Jonathan Pryce", "Type": "Actor"},
                                    {"Name": "Terry Gilliam", "Type": "Director"},
                                    {"Name": "Terry Jones", "Type": "Director"},
                                    {"Name": "Tom Stoppard", "Type": "Writer"},
                                    {"Name": "Arnon Milchan", "Type": "Producer"},
                                ],
                            },
                            {"Id": "movie2", "People": []},
                        ]
                    },
                )
            include_types = params.get("includeItemTypes")
            if include_types == "Season":
                assert params.get("parentId") == "lib1"
                assert "fields" not in params
                return httpx2.Response(
                    200,
                    json={
                        "Items": [
                            {
                                "Id": "s1",
                                "SeriesId": "show1",
                                "IndexNumber": 1,
                                "Name": "Season 1",
                            },
                            {
                                "Id": "s2",
                                "SeriesId": "show1",
                                "IndexNumber": 2,
                                "Name": "Season 2",
                            },
                        ]
                    },
                )
            if include_types == "Episode":
                assert params.get("parentId") == "lib1"
                assert params.get("limit") == "5000"
                assert params.get("fields") == "Width,MediaSources"
                seasons = ["s1", "s1", "s1", "s2", None]
                widths = [1920, 3840, 1920, None, 640]
                return httpx2.Response(
                    200,
                    json={
                        "Items": [
                            {
                                "Id": f"e{index}",
                                "SeasonId": season,
                                "SeriesId": "show1",
                                "Width": width,
                                "MediaSources": [
                                    {
                                        "Size": 1_500_000_000,
                                        "Bitrate": 8_000_000,
                                        "MediaStreams": [
                                            {
                                                "Type": "Video",
                                                "Codec": "hevc",
                                                "VideoRange": "HDR",
                                                "VideoRangeType": "HDR10Plus",
                                                "Hdr10PlusPresentFlag": True,
                                            },
                                            {
                                                "Type": "Audio",
                                                "Codec": "eac3",
                                                "Language": "jpn",
                                                "ChannelLayout": "5.1",
                                                "AudioSpatialFormat": "DolbyAtmos",
                                            },
                                            {
                                                "Type": "Subtitle",
                                                "Codec": "ass",
                                                "Language": "eng",
                                            },
                                        ],
                                    }
                                ]
                                if index == 0
                                else [],
                            }
                            for index, (season, width) in enumerate(
                                zip(seasons, widths, strict=True)
                            )
                        ]
                    },
                )
            assert params.get("fields") == (
                "Genres,ProviderIds,Path,Studios,DateCreated,DateLastMediaAdded,"
                "Tags,ProductionLocations,Width,SortName,MediaSources,Etag"
            )
            assert params.get("enableUserData") == "false"
            if params.get("parentId") == "lib2":
                assert include_types == "Movie"
                return httpx2.Response(
                    200,
                    json={
                        "Items": [
                            {
                                "Id": "movie1",
                                "Name": "Movie",
                                "Path": "/media/movies/Movie/Movie.mkv",
                                "IsFolder": False,
                                "Etag": "movie-etag",
                                "ImageTags": {"Primary": "poster-tag"},
                                "BackdropImageTags": ["background-tag"],
                                "MediaSources": [
                                    {
                                        "Size": 6_400_000_000,
                                        "Bitrate": 18_500_000,
                                        "MediaStreams": [
                                            {
                                                "Type": "Video",
                                                "Codec": "h264",
                                                "VideoRange": "HDR",
                                                "DvProfile": 7,
                                            },
                                            {
                                                "Type": "Audio",
                                                "Codec": "truehd",
                                                "Language": "eng",
                                                "ChannelLayout": "7.1",
                                                "DisplayTitle": "TrueHD 7.1 Atmos",
                                            },
                                        ],
                                    }
                                ],
                            }
                        ]
                    },
                )
            assert include_types == "Series"
            return httpx2.Response(
                200,
                json={"Items": [{"Id": "show1", "Name": "Show", "Etag": "show-etag"}]},
            )
        return httpx2.Response(404, json={})

    factory, transport = mock_client_factory(
        lambda request: _complete_listing(handler(request))
    )
    provider = JellyfinProvider(
        server=server_of(app_config, ServerType.JELLYFIN),
        server_id=TEST_SERVER_ID,
        app_config=app_config,
        client=JellyfinClient(
            server=server_of(app_config, ServerType.JELLYFIN), client_factory=factory
        ),
    )
    items = [
        item
        async for page in provider.iter_items(["1:lib2", "1:lib1"])
        for item in page
    ]

    assert transport.called

    assert [item.id for item in items] == ["movie1", "show1"]
    assert items[0].folder_path == "/media/movies/Movie"
    assert items[0].poster_url == (
        "http://jellyfin.test/Items/movie1/Images/Primary?tag=poster-tag"
    )
    # The tag names the backdrop shown, so a replaced one gets a new version.
    assert items[0].background_url == (
        "http://jellyfin.test/Items/movie1/Images/Backdrop?tag=background-tag"
    )
    assert [(item.credits, item.credits_etag) for item in items] == [
        ({}, "movie-etag"),
        ({}, "show-etag"),
    ]
    seasons = {season.num: season for season in items[1].seasons}
    assert seasons[1].episode_count == 3
    assert seasons[2].episode_count == 1
    # A show comes in each resolution its episodes do.
    assert items[1].resolutions == ("1080", "4k", "sd")
    assert items[0].video_codecs == ("H.264",)
    assert items[0].audio_codecs == ("TrueHD",)
    assert items[0].audio_languages == ("English",)
    assert items[0].audio_layouts == ("7.1",)
    assert items[0].file_size_bytes == 6_400_000_000
    assert items[0].bitrate_kbps == 18500
    assert (items[0].hdr, items[0].dolby_vision, items[0].atmos) == (True, True, True)
    assert items[1].video_codecs == ("HEVC",)
    assert items[1].audio_codecs == ("EAC3",)
    assert items[1].subtitle_codecs == ("ASS",)
    assert items[1].audio_languages == ("Japanese",)
    assert items[1].subtitle_languages == ("English",)
    assert items[1].audio_layouts == ("5.1",)
    assert (items[1].hdr, items[1].hdr10_plus, items[1].atmos) == (True, True, True)
    listed = [r.url.params.get("includeItemTypes") for r in transport.requests]
    assert listed.count("Season") == listed.count("Episode") == 1
    nobody = dict.fromkeys(CREDIT_KINDS, ())
    assert await provider.get_credits(["movie1", "movie2"]) == {
        "movie1": {
            TermKind.DIRECTOR: ("Terry Gilliam", "Terry Jones"),
            TermKind.ACTOR: ("Jonathan Pryce",),
            TermKind.WRITER: ("Tom Stoppard",),
            TermKind.PRODUCER: ("Arnon Milchan",),
        },
        "movie2": nobody,
    }


async def test_jellyfin_poll_reads_seasons_of_changed_shows_only(
    monkeypatch: pytest.MonkeyPatch,
    *,
    app_config: Settings,
) -> None:
    provider = JellyfinProvider(
        server=server_of(app_config, ServerType.JELLYFIN),
        server_id=TEST_SERVER_ID,
        app_config=app_config,
    )
    season_parents: list[str] = []
    count_parents: list[str] = []

    async def sections() -> list[dict[str, Any]]:
        return [{"ItemId": "lib1", "CollectionType": "tvshows"}]

    async def seasons(parent_id: str) -> AsyncIterator[list[dict[str, Any]]]:
        season_parents.append(parent_id)
        yield [
            {
                "Id": f"{parent_id}-s1",
                "SeriesId": parent_id,
                "IndexNumber": 1,
            }
        ]

    async def episode_counts(parent_id: str) -> EpisodeTally:
        count_parents.append(parent_id)
        return EpisodeTally(
            per_season=Counter({f"{parent_id}-s1": 5}),
            resolutions={parent_id: {"720"}},
        )

    async def items(
        _section_id: str, _item_type: str
    ) -> AsyncIterator[list[dict[str, Any]]]:
        yield [
            {
                "Id": "old",
                "Name": "Old",
                "Etag": "old-etag",
                "DateCreated": "2026-01-01T00:00:00Z",
            },
            {
                "Id": "new",
                "Name": "New",
                "Etag": "new-etag",
                "DateCreated": "2026-01-01T00:00:00Z",
                "DateLastMediaAdded": "2026-03-01T00:00:00Z",
            },
        ]

    monkeypatch.setattr(provider.client, "get_sections", sections)
    monkeypatch.setattr(provider.client, "iter_seasons", seasons)
    monkeypatch.setattr(provider.client, "tally_episodes", episode_counts)
    monkeypatch.setattr(provider.client, "iter_section_items", items)

    since = datetime(2026, 2, 1, tzinfo=UTC)
    result = [item async for page in provider.iter_items_since(since) for item in page]

    assert [item.id for item in result] == ["new"]
    assert [season.episode_count for season in result[0].seasons] == [5]
    assert result[0].resolutions == ("720",)
    assert season_parents == count_parents == ["new"]


async def test_jellyfin_leaves_out_seasons_without_a_number(
    monkeypatch: pytest.MonkeyPatch,
    *,
    app_config: Settings,
) -> None:
    provider = JellyfinProvider(
        server=server_of(app_config, ServerType.JELLYFIN),
        server_id=TEST_SERVER_ID,
        app_config=app_config,
    )

    async def sections() -> list[dict[str, Any]]:
        return [{"ItemId": "lib1", "CollectionType": "tvshows"}]

    async def seasons(_parent_id: str) -> AsyncIterator[list[dict[str, Any]]]:
        yield [
            {"Id": "s1", "SeriesId": "show1", "IndexNumber": 1},
            {"Id": "s0", "SeriesId": "show1", "IndexNumber": 0, "Name": "Specials"},
            {"Id": "unknown", "SeriesId": "show1", "Name": "Season Unknown"},
        ]

    async def episode_counts(_parent_id: str) -> EpisodeTally:
        return EpisodeTally(per_season=Counter({"s1": 3, "s0": 6, "unknown": 1}))

    async def items(
        _section_id: str, _item_type: str
    ) -> AsyncIterator[list[dict[str, Any]]]:
        yield [{"Id": "show1", "Name": "Show", "Etag": "show-etag"}]

    monkeypatch.setattr(provider.client, "get_sections", sections)
    monkeypatch.setattr(provider.client, "iter_seasons", seasons)
    monkeypatch.setattr(provider.client, "tally_episodes", episode_counts)
    monkeypatch.setattr(provider.client, "iter_section_items", items)

    result = [item async for page in provider.iter_items(["1:lib1"]) for item in page]

    assert [(s.num, s.title, s.episode_count) for s in result[0].seasons] == [
        (1, None, 3),
        (0, "Specials", 6),
    ]


async def test_jellyfin_lists_one_season_per_number(
    monkeypatch: pytest.MonkeyPatch,
    *,
    app_config: Settings,
) -> None:
    provider = JellyfinProvider(
        server=server_of(app_config, ServerType.JELLYFIN),
        server_id=TEST_SERVER_ID,
        app_config=app_config,
    )

    async def sections() -> list[dict[str, Any]]:
        return [{"ItemId": "lib1", "CollectionType": "tvshows"}]

    async def seasons(_parent_id: str) -> AsyncIterator[list[dict[str, Any]]]:
        yield [
            {"Id": "empty", "SeriesId": "show1", "IndexNumber": 1},
            {"Id": "s1", "SeriesId": "show1", "IndexNumber": 1, "Name": "Season 1"},
            {"Id": "s2", "SeriesId": "show1", "IndexNumber": 2},
            {"Id": "stray", "SeriesId": "show1", "IndexNumber": 1},
        ]

    async def episode_counts(_parent_id: str) -> EpisodeTally:
        return EpisodeTally(per_season=Counter({"s1": 8, "s2": 4, "stray": 1}))

    async def items(
        _section_id: str, _item_type: str
    ) -> AsyncIterator[list[dict[str, Any]]]:
        yield [{"Id": "show1", "Name": "Show", "Etag": "show-etag"}]

    monkeypatch.setattr(provider.client, "get_sections", sections)
    monkeypatch.setattr(provider.client, "iter_seasons", seasons)
    monkeypatch.setattr(provider.client, "tally_episodes", episode_counts)
    monkeypatch.setattr(provider.client, "iter_section_items", items)

    result = [item async for page in provider.iter_items(["1:lib1"]) for item in page]

    assert [
        (s.num, s.title, s.episode_count, s.server_item_id) for s in result[0].seasons
    ] == [(1, "Season 1", 9, "s1"), (2, None, 4, "s2")]


@pytest.mark.parametrize("client_type", [JellyfinClient, EmbyClient])
async def test_episodes_without_a_file_are_not_tallied(
    client_type: type[JellyfinClient],
    *,
    app_config: Settings,
) -> None:
    """A season of only missing or unaired episodes holds no files."""
    server_type = ServerType.EMBY if client_type is EmbyClient else ServerType.JELLYFIN
    configure(app_config, type=server_type)
    configure(app_config, url="http://server.test:8096")
    configure(app_config, api_key=SecretStr("token"))
    on_disk = {"SeriesId": "show", "LocationType": "FileSystem", "Width": 1280}
    missing = {"SeriesId": "show", "LocationType": "Virtual"}
    episodes = [
        {"Id": "s1e1", "SeasonId": "s1", **on_disk},
        {"Id": "s1e2", "SeasonId": "s1", **missing},
        {"Id": "s0e1", "SeasonId": "s0", **missing},
        {"Id": "s2e1", "SeasonId": "s2", **missing},
    ]

    def handler(request: httpx2.Request) -> httpx2.Response:
        assert request.url.path.endswith("/Items")
        return _complete_listing(httpx2.Response(200, json={"Items": episodes}))

    factory, _ = mock_client_factory(handler)
    client = media_client(client_type, app_config, client_factory=factory)
    try:
        tally = await client.tally_episodes("library")
    finally:
        await client.close()

    assert tally.per_season == {"s1": 1}
    assert tally.resolutions == {"show": {"720"}}


async def test_emby_uses_prefixed_api_and_real_episode_counts(
    *,
    app_config: Settings,
) -> None:
    configure(app_config, url="http://emby.test:8096")
    configure(app_config, api_key=SecretStr("token"))

    def handler(request: httpx2.Request) -> httpx2.Response:
        path = request.url.path
        params = request.url.params
        assert request.headers["X-Emby-Token"] == "token"

        if path == "/emby/System/Info":
            return httpx2.Response(200, json={"Id": "server-1"})
        if path == "/emby/Library/VirtualFolders/Query":
            return httpx2.Response(
                200,
                json={
                    "Items": [
                        {
                            "ItemId": "lib1",
                            "Name": "Shows",
                            "CollectionType": "tvshows",
                        },
                        {
                            "ItemId": "lib2",
                            "Name": "Movies",
                            "CollectionType": "movies",
                        },
                    ]
                },
            )
        if path == "/emby/Items":
            if params.get("Ids") == "movie1":
                assert params.get("Fields") == "People"
                assert params.get("EnableImages") == "false"
                assert params.get("EnableUserData") == "false"
                return httpx2.Response(
                    200,
                    json={
                        "Items": [
                            {
                                "Id": "movie1",
                                "People": [
                                    {"Name": "John Carpenter", "Type": "Director"}
                                ],
                            }
                        ]
                    },
                )
            include_types = params.get("IncludeItemTypes")
            if include_types == "Season":
                assert params.get("EnableImages") == "true"
                assert params.get("ParentId") == "lib1"
                assert params.get("EnableImageTypes") == "Primary"
                return httpx2.Response(
                    200,
                    json={
                        "Items": [
                            {
                                "Id": "s1",
                                "SeriesId": "show1",
                                "IndexNumber": 1,
                                "Name": "Season 1",
                            }
                        ]
                    },
                )
            if include_types == "Episode":
                assert params.get("EnableImages") == "false"
                assert params.get("ParentId") == "lib1"
                assert params.get("Limit") == "5000"
                assert params.get("EnableUserData") == "false"
                return httpx2.Response(
                    200,
                    json={"Items": [{"Id": "e1", "SeasonId": "s1"}]},
                )
            assert params.get("Fields") == (
                "ProviderIds,Path,Studios,Genres,DateCreated,ProductionYear,Tags,"
                "ProductionLocations,Width,SortName,MediaSources,Etag"
            )
            assert params.get("EnableUserData") == "false"
            assert params.get("EnableImages") == "true"
            assert params.get("EnableImageTypes") == "Primary,Backdrop"
            assert include_types in {"Movie", "Series"}
            if params.get("ParentId") == "lib2":
                assert include_types == "Movie"
                return httpx2.Response(
                    200,
                    json={
                        "Items": [
                            {
                                "Id": "movie1",
                                "Name": "Movie",
                                "ProductionYear": 1982,
                                "Path": "/media/movies/Movie/Movie.mkv",
                                "IsFolder": False,
                                "Etag": "movie-etag",
                                "Width": 3840,
                                "ProductionLocations": ["United States of America"],
                            }
                        ]
                    },
                )
            assert include_types == "Series"
            return httpx2.Response(
                200,
                json={
                    "Items": [
                        {
                            "Id": "show1",
                            "Name": "Show",
                            "Etag": "show-etag",
                            "ProductionYear": 2024,
                            "Path": "/media/shows/Show",
                            "ImageTags": {"Primary": "poster-tag"},
                            "BackdropImageTags": ["background-tag"],
                            "TagItems": [{"Name": "Kids", "Id": 7}],
                        }
                    ]
                },
            )
        return httpx2.Response(404, json={})

    factory, transport = mock_client_factory(
        lambda request: _complete_listing(handler(request))
    )
    provider = EmbyProvider(
        server=server_of(app_config, ServerType.EMBY),
        server_id=TEST_SERVER_ID,
        app_config=app_config,
        client=EmbyClient(
            server=server_of(app_config, ServerType.EMBY), client_factory=factory
        ),
    )
    items = [
        item
        async for page in provider.iter_items(["1:lib2", "1:lib1"])
        for item in page
    ]

    assert transport.called

    assert [item.id for item in items] == ["movie1", "show1"]
    movie, show = items
    assert show.year == 2024
    # Emby lists the Tags field as TagItems.
    assert show.labels == ("Kids",)
    assert show.folder_path == "/media/shows/Show"
    assert show.poster_url == (
        "http://emby.test:8096/emby/Items/show1/Images/Primary?Tag=poster-tag"
    )
    assert show.background_url == (
        "http://emby.test:8096/emby/Items/show1/Images/Backdrop?Tag=background-tag"
    )
    assert show.seasons[0].episode_count == 1
    assert movie.year == 1982
    assert movie.folder_path == "/media/movies/Movie"
    # Emby sends a movie's frame width and countries only when asked for them.
    assert movie.resolutions == ("4k",)
    assert movie.countries == ("United States of America",)
    assert (movie.credits, movie.credits_etag) == ({}, "movie-etag")
    assert (show.credits, show.credits_etag) == ({}, "show-etag")
    assert (await provider.get_credits(["movie1"]))["movie1"][TermKind.DIRECTOR] == (
        "John Carpenter",
    )
    assert (await provider.web_links()).item == (
        "http://emby.test:8096/web/index.html#!/item?id={id}&serverId=server-1"
    )


async def test_people_lookups_ask_for_few_titles_and_wait_for_a_slow_server(
    *, app_config: Settings
) -> None:
    configure(app_config, url="http://jellyfin.test")

    def handler(request: httpx2.Request) -> httpx2.Response:
        ids = request.url.params["ids"].split(",")
        return httpx2.Response(
            200,
            json={"Items": [{"Id": i} for i in ids], "TotalRecordCount": len(ids)},
        )

    factory, transport = mock_client_factory(handler)
    client = JellyfinClient(
        server=server_of(app_config, ServerType.JELLYFIN), client_factory=factory
    )
    ids = [f"{index:032x}" for index in range(60)]
    try:
        items = await client.get_people(ids)
    finally:
        await client.close()

    assert [item["Id"] for item in items] == ids
    sizes = [len(r.url.params["ids"].split(",")) for r in transport.requests]
    assert sizes == [25, 25, 10]
    assert {r.extensions["timeout"]["read"] for r in transport.requests} == {100}
