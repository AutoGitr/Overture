"""Adapting Jellyfin BoxSets to the shared collection contract."""

lazy from typing import override

lazy from overture.config import Settings
lazy from overture.domain import ArtType, MediaType, ServerType
lazy from overture.media_servers.jellyfin.client import JellyfinClient
lazy from overture.media_servers.jellyfin.provider import JellyfinProvider
lazy from overture.media_servers.wire import MediaBrowserItem
lazy from tests.helpers.media_servers import TEST_SERVER_ID, configure, server_of


class Client(JellyfinClient):
    @override
    async def get_boxsets(self) -> list[MediaBrowserItem]:
        return [
            {
                "Id": "box",
                "Name": "Saga",
                "Overview": "Every part",
                "ProviderIds": {"Tmdb": "10"},
                "Path": "/config/data/collections/Saga [boxset]",
                "ImageTags": {"Primary": "tag"},
                "DateCreated": "2026-01-01T00:00:00Z",
            },
            {"Id": "custom", "Name": "Favourites", "ProviderIds": {"Tmdb": "x"}},
        ]

    @override
    async def get_boxset_member_ids(self, boxset_id: str) -> list[str]:
        return ["m1", "m2"] if boxset_id == "box" else []


async def test_boxsets_carry_their_folder_tmdb_collection_and_members(
    app_config: Settings,
) -> None:
    configure(app_config, url="https://jellyfin.test")
    provider = JellyfinProvider(
        client=Client(server=server_of(app_config, ServerType.JELLYFIN)),
        server=server_of(app_config, ServerType.JELLYFIN),
        server_id=TEST_SERVER_ID,
        app_config=app_config,
    )

    assert provider.collections is not None
    saga, custom = await provider.collections.list_all()

    assert (saga.id, saga.title, saga.summary) == ("box", "Saga", "Every part")
    assert saga.member_ids == ("m1", "m2")
    assert (saga.tmdb_id, saga.path) == (10, "/config/data/collections/Saga [boxset]")
    # Jellyfin keeps BoxSets outside the libraries: the sync asks the members.
    assert (saga.media_type, saga.library_id) == (None, None)
    assert saga.thumb_url == "https://jellyfin.test/Items/box/Images/Primary?tag=tag"
    assert saga.art_url is None
    assert saga.added_at is not None
    assert (custom.tmdb_id, custom.member_ids) == (None, ())
    links = await provider.web_links()
    assert links.collection == "https://jellyfin.test/web/index.html#!/details?id={id}"


async def test_created_boxset_immediately_has_its_theme_folder(
    app_config: Settings,
) -> None:
    class CreatingClient(Client):
        @override
        async def create_collection(
            self, title: str, member_ids: list[str]
        ) -> tuple[str, list[str]]:
            return "new-boxset", member_ids

        @override
        async def get_item(self, item_id: str) -> MediaBrowserItem:
            return {"Id": item_id, "Path": "/config/data/collections/New [boxset]"}

    provider = JellyfinProvider(
        client=CreatingClient(server=server_of(app_config, ServerType.JELLYFIN)),
        server=server_of(app_config, ServerType.JELLYFIN),
        server_id=TEST_SERVER_ID,
        app_config=app_config,
    )
    assert provider.collections is not None
    created = await provider.collections.create(
        "movies", "New", MediaType.MOVIE, ["m1"]
    )
    assert created.path == "/config/data/collections/New [boxset]"
    assert created.member_ids == ("m1",)


async def test_boxset_image_url_carries_the_tag_an_upload_changes(
    app_config: Settings,
) -> None:
    class ImageClient(Client):
        @override
        async def get_item(self, item_id: str) -> MediaBrowserItem:
            return {
                "Id": item_id,
                "ImageTags": {"Primary": "new"},
                "BackdropImageTags": ["back"],
            }

    configure(app_config, url="https://jellyfin.test")
    provider = JellyfinProvider(
        client=ImageClient(server=server_of(app_config, ServerType.JELLYFIN)),
        server=server_of(app_config, ServerType.JELLYFIN),
        server_id=TEST_SERVER_ID,
        app_config=app_config,
    )

    assert await provider.get_collection_image_url("box", ArtType.POSTER) == (
        "https://jellyfin.test/Items/box/Images/Primary?tag=new"
    )
    assert await provider.get_collection_image_url("box", ArtType.BACKGROUND) == (
        "https://jellyfin.test/Items/box/Images/Backdrop?tag=back"
    )
