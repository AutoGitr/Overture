"""The configured servers' providers, and what each kind of server offers."""

lazy from typing import Any

lazy import httpx2
lazy import pytest

lazy from overture.config import Settings
lazy from overture.domain import DeliveryChannel, ServerType, library_id
lazy from overture.media_servers.collections import UploadThemes
lazy from overture.media_servers.emby.provider import EmbyProvider
lazy from overture.media_servers.errors import MediaServerError
lazy from overture.media_servers.jellyfin.provider import JellyfinProvider
lazy from overture.media_servers.plex.provider import PlexProvider
lazy from overture.media_servers.registry import Provider, ProviderRegistry
lazy from overture.services.collections.access import CollectionServers
lazy from overture.utils.errors import ConflictError
lazy from tests.helpers.media_servers import (
    TEST_SERVER_ID,
    attached_registry,
    configure,
    server_of,
)
lazy from tests.helpers.scripted_servers import TOKEN, URL, Scripted


@pytest.fixture
def registry(app_config: Settings) -> ProviderRegistry:
    """A server of each kind, numbered from 1."""
    app_config.MEDIA_SERVERS = tuple(
        server_of(app_config, kind).model_copy(update={"name": f"{kind}_server"})
        for kind in ServerType
    )
    registry = ProviderRegistry(app_config=app_config)
    registry.attach(
        {server.key: index for index, server in enumerate(app_config.MEDIA_SERVERS, 1)}
    )
    return registry


async def test_each_configured_server_has_one_provider_the_lead_first(
    registry: ProviderRegistry,
) -> None:
    assert registry.server_ids() == [1, 2, 3]
    assert [type(provider) for provider in registry.providers()] == [
        PlexProvider,
        JellyfinProvider,
        EmbyProvider,
    ]
    assert registry.get(2) is registry.find(2)
    assert registry.find(9) is None
    with pytest.raises(ConflictError, match="no longer configured"):
        registry.get(9)
    await registry.close()


async def test_a_server_that_does_not_answer_is_left_out_unless_none_does(
    registry: ProviderRegistry,
) -> None:
    down = {1, 3}

    async def name(provider: Provider) -> str:
        if provider.server_id in down:
            raise MediaServerError(f"{provider.server.title} is not answering")
        return provider.server.title

    [(provider, title)] = await registry.answers(name)
    assert (provider.server_id, title) == (2, provider.server.title)

    down.add(2)
    with pytest.raises(MediaServerError, match="is not answering"):
        await registry.answers(name)


@pytest.mark.parametrize(
    ("kind", "smart"),
    [(ServerType.PLEX, True), (ServerType.JELLYFIN, False), (ServerType.EMBY, False)],
)
def test_each_server_offers_the_collection_capabilities_its_kind_has(
    app_config: Settings, kind: ServerType, *, smart: bool
) -> None:
    server = configure(app_config, type=kind)
    registry = attached_registry(app_config)
    collections = registry.get(TEST_SERVER_ID).collections
    servers = CollectionServers(registry)
    library = library_id(TEST_SERVER_ID, "movies")

    assert isinstance(collections.themes, UploadThemes) is (kind is ServerType.PLEX)
    assert (collections.themes is DeliveryChannel.FILE) is (kind is ServerType.JELLYFIN)
    if smart:
        assert servers.smart(library) is collections.smart
    else:
        with pytest.raises(ConflictError) as refused:
            servers.smart(library)
        assert str(refused.value) == f"{server.title} has no smart filters."


def test_credentials_are_sent_to_the_server_alone(any_server: Scripted[Any]) -> None:
    credentials = {
        ServerType.PLEX: {"X-Plex-Token": TOKEN},
        ServerType.JELLYFIN: {"Authorization": f'MediaBrowser Token="{TOKEN}"'},
        ServerType.EMBY: {"X-Emby-Token": TOKEN},
    }[any_server.kind]
    provider = any_server.provider

    assert provider.get_download_headers(f"{URL}/poster") == credentials
    assert provider.get_download_headers(f"https://example.test/?next={URL}") == {}


async def test_the_server_is_asked_for_libraries_by_its_own_keys(
    any_server: Scripted[Any],
) -> None:
    libraries = [
        ("shows", "A Shows", "show", "tvshows"),
        ("z", "Z Movies", "movie", "movies"),
        ("music", "Music", "artist", "music"),
        ("a", "A Movies", "movie", "movies"),
    ]
    folders = [
        {"ItemId": key, "Name": title, "CollectionType": kind}
        for key, title, _, kind in libraries
    ]
    sections = [
        {"key": key, "title": title, "type": kind} for key, title, kind, _ in libraries
    ]

    def listed(_request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            200,
            json={
                ServerType.PLEX: {"MediaContainer": {"Directory": sections}},
                ServerType.JELLYFIN: folders,
                ServerType.EMBY: {"Items": folders},
            }[any_server.kind],
        )

    any_server.routes["*"] = listed
    provider = any_server.provider

    # Movies come first, then each by title; other libraries hold nothing for it.
    assert [library.key for library in await provider.get_sections()] == [
        "a",
        "z",
        "shows",
    ]
    chosen = await provider.select_sections(["1:shows", "1:z"])
    assert [library.library_id for library in chosen] == ["1:z", "1:shows"]
    assert provider.section_key("1:shows") == "shows"
    for other in ("2:shows", "shows"):
        with pytest.raises(MediaServerError, match="is not one of"):
            provider.section_key(other)
