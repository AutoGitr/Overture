"""Shared provider section sorting and selection through a concrete adapter."""

lazy import pytest

lazy from overture.config import Settings
lazy from overture.domain import MediaType, ServerType
lazy from overture.media_servers.adapters import (
    ItemIdentity,
    ServerSection,
    ServerTheme,
)
lazy from overture.media_servers.errors import MediaServerError
lazy from overture.media_servers.jellyfin import JellyfinProvider
lazy from tests.helpers.media_servers import TEST_SERVER_ID, served_item, server_of


@pytest.fixture
def provider(monkeypatch: pytest.MonkeyPatch, app_config: Settings) -> JellyfinProvider:
    provider = JellyfinProvider(
        server=server_of(app_config, ServerType.JELLYFIN),
        server_id=TEST_SERVER_ID,
        app_config=app_config,
    )

    async def list_sections() -> list[ServerSection]:
        return [
            ServerSection("shows", "A Shows", MediaType.SHOW, library_id="1:shows"),
            ServerSection("z", "Z Movies", MediaType.MOVIE, library_id="1:z"),
            ServerSection("a", "A Movies", MediaType.MOVIE, library_id="1:a"),
        ]

    monkeypatch.setattr(provider, "_list_sections", list_sections)
    return provider


async def test_sections_list_movies_first_then_by_title(
    provider: JellyfinProvider,
) -> None:
    assert [section.key for section in await provider.get_sections()] == [
        "a",
        "z",
        "shows",
    ]
    selected = await provider.select_sections(["1:shows", "1:z"])
    assert [section.key for section in selected] == ["z", "shows"]


def test_a_library_is_asked_for_by_its_own_servers_key(
    provider: JellyfinProvider,
) -> None:
    assert provider.section_key("1:shows") == "shows"
    for other in ("2:shows", "shows"):
        with pytest.raises(MediaServerError, match="is not one of"):
            provider.section_key(other)


async def test_theme_songs_are_named_by_the_paths_overture_sees(
    provider: JellyfinProvider, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def themes(_item_id: str) -> list[ServerTheme]:
        return [ServerTheme("1", path="/srv/a/theme.mp3"), ServerTheme("2")]

    async def found(_item: ItemIdentity) -> str:
        return "s1"

    monkeypatch.setattr(provider.client, "get_theme_songs", themes)
    monkeypatch.setattr(provider.client, "find_item_id", found)

    assert [song.path for song in await provider.get_theme_songs("s1")] == [
        provider.server.local_path("/srv/a/theme.mp3"),
        None,
    ]
    item = served_item(id=1, media_type=MediaType.MOVIE, title="Movie")
    assert await provider.find_item_id(item) == "s1"
