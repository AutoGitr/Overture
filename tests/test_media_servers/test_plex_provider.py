"""Adapting Plex listings to the shared media-server contract."""

lazy import asyncio
lazy from collections.abc import AsyncIterator
lazy from typing import Any, cast, override

lazy import pytest

lazy from overture.config import MediaServerConfig, Settings
lazy from overture.domain import ArtType, ImageSize, MediaType, ServerType, TermKind
lazy from overture.media_servers.adapters import (
    ServerItem,
    ServerSeason,
    StreamMetadata,
)
lazy from overture.media_servers.errors import MediaServerError
lazy from overture.media_servers.plex import provider as provider_module
lazy from overture.media_servers.plex.client import PlexClient
lazy from overture.media_servers.plex.provider import PlexProvider
lazy from tests.helpers.media_servers import (
    TEST_SERVER,
    TEST_SERVER_ID,
    configure,
    server_of,
)

BASE = "http://plex.test:32400"


class FakePlexClient:
    """The Plex calls the provider makes, answered from fixed rows."""

    server: MediaServerConfig = TEST_SERVER

    def __init__(
        self,
        *,
        pages: dict[str, list[dict[str, Any]]] | None = None,
        details: list[dict[str, Any]] | None = None,
    ) -> None:
        self.auth_headers = {"X-Plex-Token": "token"}
        self.pages = pages or {}
        #: Full metadata, which defaults to the listed rows themselves.
        self.details = details
        self.in_progress: set[str] = set()
        #: Each show's episode resolutions, by its rating key.
        self.resolutions: dict[str, set[str]] = {}
        #: Each show's aggregated episode stream metadata, by rating key.
        self.stream_metadata: dict[str, StreamMetadata] = {}
        self.art_fields: list[tuple[str, str]] = []

    async def get_machine_identifier(self) -> str:
        return "machine"

    async def base_url(self) -> str:
        return BASE

    async def get_sections(self) -> list[dict[str, Any]]:
        return [
            {"key": "1", "type": "movie", "title": "Movies"},
            {"key": "2", "type": "show"},
            {"key": "3", "type": "artist", "title": "Music"},
        ]

    async def iter_section_items(self, section_key: str) -> AsyncIterator[list[Any]]:
        if section_key in self.pages:
            yield self.pages[section_key]

    async def get_full_metadata(
        self, rating_keys: list[str], **_: object
    ) -> list[dict[str, Any]]:
        rows = (
            self.details
            if self.details is not None
            else [row for page in self.pages.values() for row in page]
        )
        return [row for row in rows if str(row["ratingKey"]) in rating_keys]

    async def get_in_progress_shows(self, _section_key: str) -> set[str]:
        return self.in_progress

    async def get_show_resolutions(self, _section_key: str) -> dict[str, set[str]]:
        return self.resolutions

    async def get_show_stream_metadata(
        self, _section_key: str
    ) -> dict[str, StreamMetadata]:
        return self.stream_metadata

    async def get_collections(self, section_key: str) -> list[dict[str, Any]]:
        return [
            {
                "ratingKey": f"collection-{section_key}",
                "title": f"Collection {section_key}",
                "thumb": f"/library/metadata/collection-{section_key}/thumb/1",
                "theme": "/library/metadata/collection-1/theme/2"
                if section_key == "1"
                else None,
                "addedAt": 1_700_000_000,
            }
        ]

    async def get_collection_member_ids(self, rating_key: str) -> list[str]:
        return [f"{rating_key}-member"]

    async def asset_url(self, path: str) -> str:
        return f"{BASE}{path}"

    async def get_art_url(self, rating_key: str, field: str) -> str:
        self.art_fields.append((rating_key, field))
        return f"{BASE}/{field}"


def _provider(app_config: Settings, client: FakePlexClient) -> PlexProvider:
    configure(app_config, type=ServerType.PLEX)
    client.server = configure(app_config, url=BASE)
    return PlexProvider(
        server=server_of(app_config),
        server_id=TEST_SERVER_ID,
        app_config=app_config,
        client=cast("PlexClient", client),
    )


async def _items(provider: PlexProvider) -> list[ServerItem]:
    return [item async for page in provider.iter_items() for item in page]


async def test_sections_keep_only_movie_and_show_libraries(
    app_config: Settings,
) -> None:
    sections = await _provider(app_config, FakePlexClient()).get_sections()

    assert [(s.key, s.title, s.media_type) for s in sections] == [
        ("1", "Movies", MediaType.MOVIE),
        ("2", "2", MediaType.SHOW),
    ]


async def test_a_movie_row_is_normalised(app_config: Settings) -> None:
    client = FakePlexClient(
        pages={
            "1": [
                {
                    "ratingKey": 10,
                    "title": "Alien",
                    "year": 1979,
                    "Guid": [{"id": "tmdb://348"}, {"id": "imdb://tt0078748"}, {}],
                    "thumb": "/library/metadata/10/thumb/1",
                    "art": f"{BASE}/art.jpg?X-Plex-Token=secret",
                    "Director": [{"tag": "Ridley Scott"}, {"tag": "Second Unit"}],
                    "studio": "",
                    "Media": [{"Part": [{"file": "/movies/Alien (1979)/alien.mkv"}]}],
                },
                {"ratingKey": "11", "title": "Odd art", "thumb": "relative.jpg"},
            ]
        }
    )

    alien, odd = await _items(_provider(app_config, client))

    assert alien.id == "10"
    assert alien.guids == {"tmdb": "348", "imdb": "tt0078748"}
    assert alien.poster_url == f"{BASE}/library/metadata/10/thumb/1"
    assert alien.background_url == f"{BASE}/art.jpg"
    assert alien.folder_path == "/movies/Alien (1979)"
    assert alien.credits[TermKind.DIRECTOR] == ("Ridley Scott", "Second Unit")
    assert alien.studio is None
    assert (odd.poster_url, odd.background_url, odd.folder_path) == (None, None, None)


async def test_a_show_gets_its_folder_and_ordered_seasons(app_config: Settings) -> None:
    client = FakePlexClient(
        pages={"2": [{"ratingKey": "20", "title": "Firefly"}]},
        details=[
            {
                "ratingKey": "20",
                "childCount": 2,
                "Location": [{"path": "/shows/Firefly"}],
                "Children": {
                    "Metadata": [
                        {"ratingKey": "22", "index": 1, "leafCount": 14},
                        {"ratingKey": "21", "index": 0, "leafCount": 3, "thumb": "/s0"},
                    ]
                },
            }
        ],
    )

    [show] = await _items(_provider(app_config, client))

    assert show.folder_path == "/shows/Firefly"
    assert show.seasons == [
        ServerSeason(
            num=0, episode_count=3, poster_url=f"{BASE}/s0", server_item_id="21"
        ),
        ServerSeason(num=1, episode_count=14, server_item_id="22"),
    ]


async def test_tags_come_from_the_full_metadata_not_the_listing(
    app_config: Settings,
) -> None:
    client = FakePlexClient(
        pages={"1": [{"ratingKey": "10", "Genre": [{"tag": "Drama"}]}]},
        details=[
            {
                "ratingKey": "10",
                "title": "Alien",
                "Genre": [{"tag": "Drama"}, {"tag": "Horror"}, {"tag": "Sci-Fi"}],
                "Producer": [{"tag": "Walter Hill"}],
                "Label": [{"tag": "Requests"}],
            }
        ],
    )

    [alien] = await _items(_provider(app_config, client))

    assert alien.title == "Alien"
    assert alien.genres == ("Drama", "Horror", "Sci-Fi")
    assert alien.credits[TermKind.PRODUCER] == ("Walter Hill",)
    assert alien.labels == ("Requests",)


async def test_a_show_is_in_progress_with_an_episode_partly_played(
    app_config: Settings,
) -> None:
    rows = [
        {"ratingKey": key, "childCount": 0, "leafCount": 4, "viewedLeafCount": 2}
        for key in ("20", "30")
    ]
    client = FakePlexClient(pages={"2": rows})
    client.in_progress = {"30"}

    started, midway = await _items(_provider(app_config, client))

    assert (started.in_progress, midway.in_progress) == (False, True)


INCOMPLETE_SHOWS: list[tuple[list[dict[str, Any]], str]] = [
    ([], "did not return a listed item"),
    (
        [{"ratingKey": "20", "childCount": 2, "Children": {"Metadata": []}}],
        "incomplete season list",
    ),
    (
        [
            {
                "ratingKey": "20",
                "childCount": 1,
                "Children": {"Metadata": [{"ratingKey": "21", "index": 1}]},
            }
        ],
        "season without its episode count",
    ),
]


@pytest.mark.parametrize(("details", "message"), INCOMPLETE_SHOWS)
async def test_an_incomplete_show_fails_the_listing(
    app_config: Settings, details: list[dict[str, Any]], message: str
) -> None:
    client = FakePlexClient(pages={"2": [{"ratingKey": "20"}]}, details=details)

    with pytest.raises(MediaServerError, match=message):
        await _items(_provider(app_config, client))


async def test_a_show_with_too_many_seasons_fails_the_listing(
    app_config: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(provider_module, "MAX_SEASONS_PER_SHOW", 1)
    seasons = [{"ratingKey": str(n), "index": n, "leafCount": 1} for n in (1, 2)]
    client = FakePlexClient(
        pages={"2": [{"ratingKey": "20"}]},
        details=[
            {"ratingKey": "20", "childCount": 2, "Children": {"Metadata": seasons}}
        ],
    )

    with pytest.raises(MediaServerError, match="too many seasons"):
        await _items(_provider(app_config, client))


async def test_sized_art_goes_through_the_transcoder_in_the_slot_shape(
    app_config: Settings,
) -> None:
    provider = _provider(app_config, FakePlexClient())

    original = await provider.build_provider_art_request("10", ArtType.POSTER, None)
    background = await provider.build_provider_art_request(
        "10", ArtType.BACKGROUND, ImageSize.DISPLAY
    )

    assert (original.url, original.params) == (
        f"{BASE}/library/metadata/10/thumb",
        None,
    )
    assert original.headers == {"X-Plex-Token": "token"}
    assert background.url == f"{BASE}/photo/:/transcode"
    assert background.params is not None
    width, height = int(background.params["width"]), int(background.params["height"])
    assert background.params["url"] == "/library/metadata/10/art"
    assert height == width * 9 // 16


async def test_active_art_is_read_from_the_field_holding_it(
    app_config: Settings,
) -> None:
    client = FakePlexClient()
    provider = _provider(app_config, client)

    await provider.get_active_art_url("10", ArtType.BACKGROUND)
    await provider.get_active_art_url("10", ArtType.SEASON_POSTER)

    assert client.art_fields == [("10", "art"), ("10", "thumb")]


async def test_collections_are_listed_with_their_library_members_and_theme(
    app_config: Settings,
) -> None:
    provider = _provider(app_config, FakePlexClient())

    assert provider.collections is not None
    movies, shows = await provider.collections.list_all()

    assert (movies.id, movies.media_type, movies.library_id) == (
        "collection-1",
        MediaType.MOVIE,
        "1:1",
    )
    assert movies.member_ids == ("collection-1-member",)
    assert movies.theme_id == "/library/metadata/collection-1/theme/2"
    assert movies.thumb_url == f"{BASE}/library/metadata/collection-1/thumb/1"
    assert movies.added_at is not None
    assert (shows.media_type, shows.theme_id, shows.tmdb_id) == (
        MediaType.SHOW,
        None,
        None,
    )


async def test_collection_members_are_read_four_at_a_time_in_the_listed_order(
    app_config: Settings,
) -> None:
    reading = 0
    most = 0

    class SlowPlexClient(FakePlexClient):
        @override
        async def get_collections(self, section_key: str) -> list[dict[str, Any]]:
            return [{"ratingKey": f"{section_key}-{index}"} for index in range(5)]

        @override
        async def get_collection_member_ids(self, rating_key: str) -> list[str]:
            nonlocal reading, most
            reading += 1
            most = max(most, reading)
            await asyncio.sleep(0)
            reading -= 1
            return [f"{rating_key}-member"]

    provider = _provider(app_config, SlowPlexClient())
    assert provider.collections is not None

    found = await provider.collections.list_all()

    ids = [f"{section}-{index}" for section in "12" for index in range(5)]
    assert [collection.id for collection in found] == ids
    assert [collection.member_ids for collection in found] == [
        (f"{key}-member",) for key in ids
    ]
    assert most == 4


async def test_plex_extracts_movie_and_show_stream_metadata(
    app_config: Settings,
) -> None:
    show_meta = StreamMetadata(
        audio_languages={"English", "Japanese"},
        subtitle_languages={"English"},
        video_codecs={"HEVC"},
        audio_codecs={"EAC3"},
        subtitle_codecs={"ASS"},
        audio_layouts={"5.1"},
        hdr=True,
        dolby_vision=False,
        hdr10_plus=True,
        atmos=False,
        seen_media=True,
    )
    client = FakePlexClient(
        pages={
            "1": [
                {
                    "ratingKey": "10",
                    "title": "Dune",
                    "Media": [
                        {
                            "bitrate": 24500,
                            "audioChannels": 8,
                            "audioCodec": "dca-ma",
                            "Part": [
                                {
                                    "file": "/movies/Dune/Dune.mkv",
                                    "size": 12_500_000_000,
                                    "Stream": [
                                        {
                                            "streamType": 1,
                                            "codec": "hevc",
                                            "colorTrc": "smpte2084",
                                            "displayTitle": "4K DoVi (HEVC Main 10)",
                                        },
                                        {
                                            "streamType": 2,
                                            "codec": "truehd",
                                            "profile": "Dolby Atmos",
                                            "language": "English",
                                            "languageCode": "eng",
                                            "audioChannelLayout": "7.1",
                                        },
                                        {
                                            "streamType": 2,
                                            "codec": "dca",
                                            "channels": 6,
                                        },
                                        {
                                            "streamType": 3,
                                            "codec": "hdmv_pgs_subtitle",
                                            "language": "French",
                                            "languageCode": "fre",
                                        },
                                    ],
                                }
                            ],
                        }
                    ],
                }
            ],
            "2": [
                {"ratingKey": "20", "title": "Arcane", "childCount": 1, "leafCount": 9}
            ],
        },
        details=[
            {
                "ratingKey": "10",
                "title": "Dune",
                "Media": [
                    {
                        "bitrate": 24500,
                        "audioChannels": 8,
                        "audioCodec": "dca-ma",
                        "Part": [
                            {
                                "file": "/movies/Dune/Dune.mkv",
                                "size": 12_500_000_000,
                                "Stream": [
                                    {
                                        "streamType": 1,
                                        "codec": "hevc",
                                        "colorTrc": "smpte2084",
                                        "displayTitle": "4K DoVi (HEVC Main 10)",
                                    },
                                    {
                                        "streamType": 2,
                                        "codec": "truehd",
                                        "profile": "Dolby Atmos",
                                        "language": "English",
                                        "languageCode": "eng",
                                        "audioChannelLayout": "7.1",
                                    },
                                    {"streamType": 2, "codec": "dca", "channels": 6},
                                    {
                                        "streamType": 3,
                                        "codec": "hdmv_pgs_subtitle",
                                        "language": "French",
                                        "languageCode": "fre",
                                    },
                                ],
                            }
                        ],
                    }
                ],
            },
            {
                "ratingKey": "20",
                "title": "Arcane",
                "childCount": 1,
                "leafCount": 9,
                "Children": {
                    "Metadata": [{"ratingKey": "21", "index": 1, "leafCount": 9}]
                },
            },
        ],
    )
    client.stream_metadata = {"20": show_meta}

    dune, arcane = await _items(_provider(app_config, client))

    assert dune.video_codecs == ("HEVC",)
    assert dune.audio_codecs == ("DTS", "TrueHD")
    assert dune.subtitle_codecs == ("PGS",)
    assert dune.audio_languages == ("English",)
    assert dune.subtitle_languages == ("French",)
    assert dune.audio_layouts == ("7.1",)
    assert (dune.hdr, dune.dolby_vision, dune.hdr10_plus, dune.atmos) == (
        True,
        True,
        False,
        True,
    )
    assert dune.file_size_bytes == 12_500_000_000
    assert dune.bitrate_kbps == 24500

    assert arcane.video_codecs == ("HEVC",)
    assert arcane.audio_codecs == ("EAC3",)
    assert arcane.subtitle_codecs == ("ASS",)
    assert arcane.audio_languages == ("English", "Japanese")
    assert arcane.subtitle_languages == ("English",)
    assert arcane.audio_layouts == ("5.1",)
    assert (arcane.hdr, arcane.dolby_vision, arcane.hdr10_plus, arcane.atmos) == (
        True,
        False,
        True,
        False,
    )


async def test_streams_that_say_little_are_read_from_their_versions(
    app_config: Settings,
) -> None:
    """Plex names codecs and profiles on a version as well as on its streams."""
    media = [
        {
            "videoCodec": "hevc",
            "videoProfile": "DoVi P8",
            "audioProfile": "Dolby Atmos",
            "Part": [
                {
                    "file": "/movies/Dune/Dune.mkv",
                    "Stream": [
                        {"streamType": 1, "displayTitle": "HDR10+"},
                        {"streamType": 1, "displayTitle": "SDR"},
                        {"streamType": 2},
                        {"streamType": 3},
                        {"streamType": 4},
                    ],
                }
            ],
        }
    ]
    client = FakePlexClient(
        pages={"1": [{"ratingKey": "10", "title": "Dune", "Media": media}]}
    )

    [dune] = await _items(_provider(app_config, client))

    assert dune.video_codecs == ("HEVC",)
    assert (dune.audio_codecs, dune.subtitle_codecs) == ((), ())
    assert (dune.hdr, dune.dolby_vision, dune.hdr10_plus, dune.atmos) == (
        True,
        True,
        True,
        True,
    )
