"""Provider metadata is validated before it reaches synchronization."""

lazy import pytest

lazy from overture.config import Settings
lazy from overture.domain import ArtType
lazy from overture.media_servers.adapters import (
    audio_layout_label,
    stream_codec_label,
    stream_language_label,
)
lazy from overture.media_servers.emby.client import EmbyClient
lazy from overture.media_servers.errors import MediaServerError
lazy from overture.media_servers.jellyfin.client import JellyfinClient
lazy from overture.media_servers.plex.client import PlexClient
lazy from overture.media_servers.wire import media_browser_items
lazy from tests.helpers.media_servers import media_client, server_of


async def _list_items(client: PlexClient | JellyfinClient) -> None:
    """Read every page of a movie section."""
    pages = (
        client.iter_section_items("1")
        if isinstance(client, PlexClient)
        else client.iter_section_items("1", "Movie")
    )
    async for _page in pages:
        pass


@pytest.mark.parametrize("metadata", [{"TotalRecordCount": 2}, {"StartIndex": 1}])
def test_unpaginated_listing_must_contain_the_complete_result(
    metadata: dict[str, int],
) -> None:
    with pytest.raises(MediaServerError):
        media_browser_items({"Items": [{"Id": "1"}], **metadata})


@pytest.mark.parametrize("client_type", [PlexClient, JellyfinClient, EmbyClient])
@pytest.mark.parametrize("malformed", [[], {}, {"unexpected": "payload"}])
async def test_item_listing_rejects_malformed_envelopes(
    client_type: type[PlexClient | JellyfinClient],
    malformed: object,
    monkeypatch: pytest.MonkeyPatch,
    *,
    app_config: Settings,
) -> None:
    async def response(*_args: object, **_kwargs: object) -> object:
        return malformed

    client = media_client(client_type, app_config)
    monkeypatch.setattr(client, "_get", response)
    with pytest.raises(MediaServerError):
        await _list_items(client)


@pytest.mark.parametrize("client_type", [PlexClient, JellyfinClient, EmbyClient])
async def test_item_listing_rejects_invalid_field_types(
    client_type: type[PlexClient | JellyfinClient],
    monkeypatch: pytest.MonkeyPatch,
    *,
    app_config: Settings,
) -> None:
    client = media_client(client_type, app_config)
    payload = (
        {"MediaContainer": {"Metadata": [{"ratingKey": "1", "year": "invalid"}]}}
        if isinstance(client, PlexClient)
        else {"Items": [{"Id": "1", "ProductionYear": "invalid"}]}
    )

    async def response(*_args: object, **_kwargs: object) -> object:
        return payload

    monkeypatch.setattr(client, "_get", response)
    with pytest.raises(MediaServerError):
        await _list_items(client)


@pytest.mark.parametrize("client_type", [JellyfinClient, EmbyClient])
async def test_media_browser_listing_accepts_nullable_optional_metadata(
    client_type: type[JellyfinClient],
    monkeypatch: pytest.MonkeyPatch,
    *,
    app_config: Settings,
) -> None:
    metadata = {"Id": "1", "Name": None, "ImageTags": None, "ProviderIds": None}

    async def response(*_args: object, **_kwargs: object) -> object:
        return {"Items": [metadata], "TotalRecordCount": 1}

    client = media_client(client_type, app_config)
    monkeypatch.setattr(client, "_get", response)
    pages = client.iter_section_items("1", "Movie")
    assert [item async for page in pages for item in page] == [metadata]


async def test_plex_empty_container_is_an_empty_listing(
    monkeypatch: pytest.MonkeyPatch, *, app_config: Settings
) -> None:
    async def response(*_args: object, **_kwargs: object) -> object:
        return {"MediaContainer": {"size": 0, "totalSize": 0}}

    client = PlexClient(server=server_of(app_config), app_config=app_config)
    monkeypatch.setattr(client, "_get", response)
    pages = client.iter_section_items("1")
    assert [item async for page in pages for item in page] == []


@pytest.mark.parametrize("client_type", [PlexClient, JellyfinClient, EmbyClient])
async def test_section_listing_without_total_is_not_a_complete_snapshot(
    client_type: type[PlexClient | JellyfinClient],
    monkeypatch: pytest.MonkeyPatch,
    *,
    app_config: Settings,
) -> None:
    client = media_client(client_type, app_config)
    payload = (
        {"MediaContainer": {"Metadata": [{"ratingKey": "1"}]}}
        if isinstance(client, PlexClient)
        else {"Items": [{"Id": "1"}]}
    )

    async def response(*_args: object, **_kwargs: object) -> object:
        return payload

    monkeypatch.setattr(client, "_get", response)
    pages = (
        client.iter_section_items("1")
        if isinstance(client, PlexClient)
        else client.iter_section_items("1", "Movie")
    )
    with pytest.raises(MediaServerError, match="listing total"):
        async for _page in pages:
            pass


async def test_plex_metadata_page_ignores_non_section_directory_elements(
    monkeypatch: pytest.MonkeyPatch, *, app_config: Settings
) -> None:
    payload = {
        "MediaContainer": {
            "size": 1,
            "totalSize": 1,
            "Directory": [
                {"leafCount": 84, "thumb": "/thumb", "title": "All episodes"}
            ],
            "Metadata": [{"ratingKey": "10", "title": "Season 1"}],
        }
    }

    async def response(*_args: object, **_kwargs: object) -> object:
        return payload

    client = PlexClient(server=server_of(app_config), app_config=app_config)
    monkeypatch.setattr(client, "_get", response)
    items = await client.get_children("1")
    assert len(items) == 1
    assert items[0]["ratingKey"] == "10"


async def test_plex_sections_rejects_items_without_type(
    monkeypatch: pytest.MonkeyPatch, *, app_config: Settings
) -> None:
    payload = {
        "MediaContainer": {
            "size": 1,
            "totalSize": 1,
            "Directory": [
                {"leafCount": 84, "thumb": "/thumb", "title": "All episodes"}
            ],
        }
    }

    async def response(*_args: object, **_kwargs: object) -> object:
        return payload

    client = PlexClient(server=server_of(app_config), app_config=app_config)
    monkeypatch.setattr(client, "_get", response)
    with pytest.raises(MediaServerError):
        await client.get_sections()


def _page(*ids: str, total: int) -> dict[str, object]:
    return {"Items": [{"Id": identity} for identity in ids], "TotalRecordCount": total}


@pytest.mark.parametrize(
    ("pages", "message"),
    [
        ([_page("1", "2", "3", total=3)], "oversized page"),
        ([_page("1", "2", total=1)], "inconsistent item count"),
        ([_page("1", "1", total=4)], "missing or duplicate item IDs"),
    ],
)
async def test_a_listing_that_contradicts_itself_is_refused(
    pages: list[dict[str, object]],
    message: str,
    monkeypatch: pytest.MonkeyPatch,
    app_config: Settings,
) -> None:
    async def response(*_args: object, **_kwargs: object) -> object:
        return pages.pop(0)

    monkeypatch.setattr(JellyfinClient, "_PAGE_SIZE", 2)
    client = media_client(JellyfinClient, app_config)
    monkeypatch.setattr(client, "_get", response)
    with pytest.raises(MediaServerError, match=message):
        await _list_items(client)


async def test_a_server_repeating_its_artwork_page_is_refused(
    monkeypatch: pytest.MonkeyPatch, app_config: Settings
) -> None:
    """The images have no IDs, so the same full page again is the only sign."""
    image = {"Url": "https://images.test/a.jpg", "Type": "Primary"}

    async def response(*_args: object, **_kwargs: object) -> object:
        return {"Images": [image, image]}

    monkeypatch.setattr(JellyfinClient, "_PAGE_SIZE", 2)
    client = media_client(JellyfinClient, app_config)
    monkeypatch.setattr(client, "_get", response)
    with pytest.raises(MediaServerError, match="repeated a page"):
        await client.get_art_candidates("1", ArtType.POSTER)


def test_streams_are_labelled_by_what_the_server_says_of_them() -> None:
    assert stream_language_label("Klingon", "xx") == "Klingon"
    assert stream_language_label("French", "xx") == "French"
    assert stream_language_label(None, "xx") == "xx"
    assert stream_language_label("Unknown", "und") is None
    assert stream_codec_label("pcm_s16le") == "PCM"
    assert audio_layout_label("(side)", 6) == "5.1"
    assert audio_layout_label(None, 11) == "11.0"
    assert audio_layout_label("stereo(downmix)") == "Stereo"
