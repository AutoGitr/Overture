"""Each server offers the collection capabilities its kind has, and no others."""

lazy import pytest

lazy from overture.config import Settings
lazy from overture.domain import ServerType, library_id
lazy from overture.media_servers.collections import (
    CollectionSupport,
    FolderThemes,
    NoCollectionThemes,
    UploadThemes,
)
lazy from overture.services.collections.access import CollectionServers
lazy from overture.utils.errors import PublicServiceError
lazy from tests.media_servers import TEST_SERVER_ID, attached_registry, configure


@pytest.mark.parametrize(
    ("server_type", "themes", "smart"),
    [
        (ServerType.PLEX, UploadThemes, True),
        (ServerType.JELLYFIN, FolderThemes, False),
        (ServerType.EMBY, NoCollectionThemes, False),
    ],
)
def test_each_server_offers_the_collection_capabilities_its_kind_has(
    app_config: Settings,
    server_type: ServerType,
    themes: type[CollectionSupport],
    *,
    smart: bool,
) -> None:
    configure(app_config, type=server_type)
    provider = attached_registry(app_config).get(TEST_SERVER_ID)

    assert type(provider).keeps_collections
    assert provider.collections is not None
    assert isinstance(provider.collections.themes, themes)
    assert (provider.collections.smart is not None) is smart


def test_a_server_without_filters_of_its_own_is_refused_smart_ones(
    app_config: Settings,
) -> None:
    configure(app_config, type=ServerType.JELLYFIN)
    servers = CollectionServers(attached_registry(app_config))

    with pytest.raises(PublicServiceError) as refused:
        servers.smart(library_id(TEST_SERVER_ID, "movies"))

    assert refused.value.status_code == 400
    assert refused.value.message == "Jellyfin has no smart filters."
