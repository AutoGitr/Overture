"""Coverage for collection listing, theme, matching, monitoring and image actions."""

lazy from collections.abc import Callable, Collection
lazy from contextlib import nullcontext
lazy from datetime import date
lazy from functools import partial
lazy from pathlib import Path
lazy from typing import Any, get_args, override

lazy import pytest
lazy from sqlmodel.ext.asyncio.session import AsyncSession

lazy from overture.config import Settings
lazy from overture.db.ledger import Destination, delivery, select_art
lazy from overture.db.models.media_collection import (
    MediaCollection,
    MediaCollectionMember,
)
lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.session import Database
lazy from overture.domain import (
    ArtType,
    AssetStatus,
    CollectionOrder,
    DeliveryChannel,
    ImageSize,
    MediaType,
    ServerAsset,
    ServerType,
    ThemeIdSource,
    ThemeRunSource,
)
lazy from overture.media_servers.errors import MediaServerError
lazy from overture.media_servers.jellyfin.provider import JellyfinProvider
lazy from overture.media_servers.plex.collections import PlexCollections
lazy from overture.media_servers.plex.provider import PlexProvider
lazy from overture.repositories.collections import CollectionRepository
lazy from overture.schemas.collections import (
    BulkCollectionOperation,
    CollectionPreviewRequest,
    SetCollectionThemeRequest,
)
lazy from overture.schemas.criteria import FilterGroup, MdblistSource, SourceCondition
lazy from overture.schemas.removal import AssetRemoval
lazy from overture.services.collections.service import CollectionsService
lazy from overture.services.downloads.queue import JobTarget
lazy from overture.utils.art_urls import PublicArtUrl
lazy from overture.utils.errors import (
    ConflictError,
    NotFoundError,
)
lazy from tests.helpers.asset_run_helpers import disable_catalog, enable_catalog
lazy from tests.helpers.collection_fakes import (
    Manager,
    collections_service,
)
lazy from tests.helpers.collection_helpers import (
    library_rule,
    managing_rule,
    shown_on_server,
    stored_collection,
)
lazy from tests.helpers.factories import (
    catalog_entry,
    png_header,
    seed_asset,
    seed_theme,
    server_ref,
    theme_of,
)
lazy from tests.helpers.media_servers import TEST_SERVER_ID, configure, server_of
lazy from tests.helpers.runtime_helpers import (
    NoopProviderRegistry,
    RecordingPublisher,
    idle_downloads,
    queued_targets,
    static_images,
)


class RecordedThemes(PlexCollections):
    """Plex's collections, whose theme deletions are recorded instead of sent."""

    def __init__(self, server: FakePlex) -> None:
        super().__init__(server)
        self._server = server

    @override
    async def delete_theme(self, server_item_id: str) -> None:
        if self._server.delete_error:
            raise self._server.delete_error
        self._server.deleted_theme_for.append(server_item_id)


class FakePlex(PlexProvider):
    """A Plex provider that records what it was asked instead of calling Plex."""

    def __init__(
        self, *, app_config: Settings, delete_error: Exception | None = None
    ) -> None:
        super().__init__(
            server_of(app_config), server_id=TEST_SERVER_ID, app_config=app_config
        )
        self.delete_error = delete_error
        self.deleted_theme_for: list[str] = []
        self.image_requests: list[tuple[str, ArtType, ImageSize | None, str]] = []
        self.collections = RecordedThemes(self)

    @override
    async def collection_image_url(
        self,
        server_item_id: str,
        art_type: ArtType,
        size: ImageSize | None,
        *,
        current_url: str,
    ) -> str:
        self.image_requests.append((server_item_id, art_type, size, current_url))
        return "https://example.test/img"


def _service(
    *,
    app_config: Settings,
    database: Database,
    provider: Any | None = None,
    **parts: Any,
) -> CollectionsService:
    served: Any = provider or FakePlex(app_config=app_config)
    return collections_service(database, app_config, served, **parts)


async def _collection(
    session: AsyncSession,
    server_id: str | None = "c1",
    *,
    uploaded_theme: str | None = None,
    shown: dict[str, str] | None = None,
    **fields: Any,
) -> MediaCollection:
    """Store a managed collection.

    *uploaded_theme* is the theme Overture uploaded to its copy, and *shown*
    what the copy shows otherwise, as :func:`shown_on_server` takes it.
    """
    row = stored_collection(
        server_item_id=server_id,
        media_type=MediaType.MOVIE,
        title=f"Collection {server_id}",
        **fields,
    )
    if shown is not None:
        shown_on_server(row, **shown)
    if uploaded_theme is not None:
        seed_theme(
            row,
            "abcDEF12345",
            destination=Destination(TEST_SERVER_ID, server_id, DeliveryChannel.UPLOAD),
            uploaded_as=uploaded_theme,
        )
    session.add(row)
    await session.flush()
    session.add(managing_rule(row.id or 0))
    await session.commit()
    return row


@pytest.fixture
def make_service(
    app_config: Settings, database: Database
) -> Callable[..., CollectionsService]:
    return partial(_service, app_config=app_config, database=database)


async def test_every_action_is_refused_without_a_media_server(
    *, app_config: Settings, database: Database
) -> None:
    service = collections_service(
        database, app_config, None, registry=NoopProviderRegistry()
    )
    for call in (
        service.reader.listed(),
        service.reader.get(1),
        service.themes.queue(
            1,
            SetCollectionThemeRequest(youtube_id="a" * 11),
        ),
        service.reader.image(1, ArtType.POSTER, None),
    ):
        with pytest.raises(ConflictError):
            await call


async def test_the_collection_list_shows_each_ones_catalog_theme(
    make_service: Callable[..., CollectionsService], db_session: AsyncSession
) -> None:
    await _collection(db_session, "c1", tmdb_collection_id=10)
    await _collection(db_session, "c2", shown={"theme": "/theme/1"})
    db_session.add(
        catalog_entry(
            "collection",
            tmdb_id=10,
            title="Star Wars Collection",
            youtube_id_overturedb="a" * 11,
        )
    )
    await db_session.commit()
    await disable_catalog(db_session)
    service = make_service()

    disabled = await service.reader.listed()
    await enable_catalog(db_session)
    enabled = {c.id: c for c in await service.reader.listed()}

    assert sorted(c.id for c in disabled) == [1, 2]
    assert not any(c.catalog_complete for c in disabled)
    assert enabled[1].catalog_complete is True
    # The copy plays a theme of its own, which Overture holds nothing of.
    theme = enabled[2].assets.theme
    assert theme.status is AssetStatus.PARTIAL
    assert [(d.present, d.delivered) for d in theme.deliveries] == [(True, False)]


async def test_get_collection_lists_members_and_catalog_candidates(
    make_service: Callable[..., CollectionsService], db_session: AsyncSession
) -> None:
    row = await _collection(db_session, tmdb_collection_id=10)
    newer = MediaItem(
        media_type=MediaType.MOVIE,
        title="Empire",
        year=1980,
        release_date=date(1980, 5, 21),
    )
    select_art(
        newer,
        ServerAsset.POSTER,
        PublicArtUrl("https://image.tmdb.org/t/p/original/empire.jpg"),
    )
    seed_asset(newer, ArtType.POSTER, file_hash="poster-hash")
    older = MediaItem(
        media_type=MediaType.MOVIE,
        title="Star Wars",
        year=1977,
        release_date=date(1977, 5, 25),
    )
    db_session.add_all([newer, older])
    await db_session.flush()
    db_session.add_all(
        MediaCollectionMember(collection_id=row.id or 0, media_item_id=item.id or 0)
        for item in (newer, older)
    )
    db_session.add(
        catalog_entry(
            "collection",
            tmdb_id=10,
            title="Star Wars Collection",
            youtube_id_themerrdb="b" * 11,
        )
    )
    await db_session.commit()
    await enable_catalog(db_session)

    detail = await make_service().reader.get(1)

    # Members are listed by release, oldest first.
    assert detail.member_ids == [older.id, newer.id]
    assert detail.youtube_id_themerrdb == "b" * 11
    assert detail.theme_unavailable is None


async def test_get_collection_raises_404_for_an_unlisted_collection(
    make_service: Callable[..., CollectionsService],
) -> None:
    service = make_service()
    with pytest.raises(NotFoundError):
        await service.reader.get(999)


async def test_set_collection_theme_enqueues_job(
    make_service: Callable[..., CollectionsService], db_session: AsyncSession
) -> None:
    await _collection(db_session)
    downloads = idle_downloads()
    service = make_service(downloads=downloads)

    result = await service.themes.queue(
        1,
        SetCollectionThemeRequest(youtube_id="abcDEF123_4"),
    )

    assert result.job_id == downloads.active[0].id
    assert queued_targets(downloads) == [
        JobTarget(ServerAsset.THEME, "abcDEF123_4", collection_id=1)
    ]


async def test_an_inactive_collection_keeps_its_theme_for_the_sync_that_restores_it(
    make_service: Callable[..., CollectionsService],
    db_session: AsyncSession,
    *,
    database: Database,
) -> None:
    await _collection(db_session, server_id=None)
    downloads = idle_downloads()
    publisher = RecordingPublisher()
    service = make_service(downloads=downloads, publisher=publisher)

    result = await service.themes.queue(
        1, SetCollectionThemeRequest(youtube_id="abcDEF123_4")
    )

    # With no copy to deliver to, the choice is all there is to hold.
    assert result.job_id is None
    assert queued_targets(downloads) == []
    async with database.read_session() as session:
        row = await CollectionRepository(session).get(1)
    assert row is not None
    assert (
        theme_of(row).youtube_id,
        theme_of(row).youtube_id_source,
        theme_of(row).theme_found_by,
        server_ref(row, ServerAsset.THEME),
    ) == (
        "abcDEF123_4",
        ThemeIdSource.SELECTION,
        ThemeRunSource.YOUTUBE_SEARCH,
        None,
    )
    assert publisher.events[-1][0] == "collection.updated"


async def test_set_collection_theme_says_why_jellyfin_cannot_store_it(
    make_service: Callable[..., CollectionsService],
    db_session: AsyncSession,
    *,
    app_config: Settings,
) -> None:
    await _collection(db_session)
    service = make_service(
        provider=JellyfinProvider(
            server=server_of(app_config, ServerType.JELLYFIN),
            server_id=TEST_SERVER_ID,
            app_config=app_config,
        )
    )

    with pytest.raises(ConflictError, match="MEDIA_SERVER_JELLYFIN_COLLECTIONS_PATH"):
        await service.themes.queue(
            1,
            SetCollectionThemeRequest(youtube_id="a" * 11),
        )


async def test_delete_collection_theme_clears_row_and_broadcasts(
    make_service: Callable[..., CollectionsService],
    db_session: AsyncSession,
    *,
    app_config: Settings,
) -> None:
    await _collection(db_session, uploaded_theme="/t/1")
    provider = FakePlex(app_config=app_config)
    publisher = RecordingPublisher()
    service = make_service(provider=provider, publisher=publisher)

    await service.themes.remove(1, AssetRemoval(delete_from_server=True))

    assert provider.deleted_theme_for == ["c1"]
    row = await CollectionRepository(db_session).get(1)
    assert row is not None
    await db_session.refresh(row)
    assert (theme_of(row).youtube_id, server_ref(row, ServerAsset.THEME)) == (
        None,
        None,
    )
    assert publisher.events[0] == (
        "collection.updated",
        {"collection_id": 1, "titles": False},
    )


async def test_delete_collection_theme_keeps_the_row_when_the_server_fails(
    make_service: Callable[..., CollectionsService],
    db_session: AsyncSession,
    *,
    app_config: Settings,
) -> None:
    await _collection(db_session, uploaded_theme="/t/1")
    service = make_service(
        provider=FakePlex(app_config=app_config, delete_error=MediaServerError("x"))
    )

    with pytest.raises(MediaServerError):
        await service.themes.remove(1, AssetRemoval(delete_from_server=True))

    row = await CollectionRepository(db_session).get(1)
    assert row is not None
    assert theme_of(row).youtube_id == "abcDEF12345"


async def test_only_a_collection_that_exists_is_monitored(
    make_service: Callable[..., CollectionsService], db_session: AsyncSession
) -> None:
    await _collection(db_session, "c1")
    service = make_service()

    single = await service.editor.set_monitored(1, monitored=False)

    assert single.monitored is False
    with pytest.raises(NotFoundError):
        await service.editor.set_monitored(999, monitored=False)


async def test_proxy_collection_image_has_no_season_posters(
    make_service: Callable[..., CollectionsService],
) -> None:
    service = make_service()
    with pytest.raises(NotFoundError):
        await service.reader.image(1, ArtType.SEASON_POSTER, None)


async def test_a_collection_shows_the_image_its_lead_copy_lists(
    make_service: Callable[..., CollectionsService],
    db_session: AsyncSession,
    *,
    app_config: Settings,
) -> None:
    await _collection(
        db_session, shown={"poster": "http://plex/library/collections/c1/composite/5"}
    )
    provider = FakePlex(app_config=app_config)
    shown = png_header(2, 3)
    service = make_service(provider=provider, images=static_images(shown))

    result = await service.reader.image(1, ArtType.POSTER, ImageSize.DISPLAY)

    assert result.content == shown
    assert provider.image_requests == [
        (
            "c1",
            ArtType.POSTER,
            ImageSize.DISPLAY,
            "http://plex/library/collections/c1/composite/5",
        )
    ]
    # Without a background sync saw, the server is not asked for one.
    with pytest.raises(NotFoundError):
        await service.reader.image(1, ArtType.BACKGROUND, None)
    assert len(provider.image_requests) == 1


#: Where a Jellyfin collection keeps its theme file.
FOLDER = Destination(TEST_SERVER_ID, "opaque-id", DeliveryChannel.FILE)


@pytest.mark.parametrize("refused", [False, True])
async def test_jellyfin_detail_validates_the_mount_and_deleting_clears_file_facts(
    make_service: Callable[..., CollectionsService],
    tmp_path: Path,
    *,
    app_config: Settings,
    database: Database,
    refused: bool,
) -> None:
    refreshed: list[str] = []

    class Jellyfin(JellyfinProvider):
        @override
        async def refresh_item(
            self, item_id: str, *, unlock: Collection[ServerAsset]
        ) -> None:
            refreshed.append(item_id)

    configure(app_config, type=ServerType.JELLYFIN, collections_path=tmp_path)
    async with database.write_session() as session:
        session.add(
            seed_theme(
                stored_collection(
                    id=1,
                    server_item_id="opaque-id",
                    media_type=MediaType.MOVIE,
                    server_path="/config/collections/Saga [boxset]",
                ),
                "a" * 11,
                file_hash="known",
                file_size=5,
                destination=FOLDER,
            )
        )
        await session.flush()
        session.add(managing_rule(1))
    service = make_service(
        provider=Jellyfin(
            server=server_of(app_config, ServerType.JELLYFIN),
            server_id=TEST_SERVER_ID,
            app_config=app_config,
        )
    )
    detail = await service.reader.get(1)
    assert detail.theme_unavailable is not None
    folder = tmp_path / "Saga [boxset]"
    folder.mkdir()
    (folder / "theme.mp3").write_bytes(b"ID3audio")
    assert (await service.reader.get(1)).theme_unavailable is None
    # A server refusing afterwards keeps the choice, though the file is gone.
    with pytest.raises(ConflictError) if refused else nullcontext():
        await service.themes.remove(
            1, AssetRemoval(delete_file=True, delete_from_server=refused)
        )
    assert not (folder / "theme.mp3").exists()
    assert refreshed == ["opaque-id"]
    async with database.read_session() as session:
        row = await session.get(MediaCollection, 1)
        assert row is not None
        assert theme_of(row).youtube_id == ("a" * 11 if refused else None)
        found = delivery(theme_of(row), FOLDER)
        assert found is None or found.observed_hash is None
    # With no file left to delete, the server has nothing to read again.
    await service.themes.remove(1, AssetRemoval(delete_file=True, forget=False))
    assert refreshed == ["opaque-id"]


@pytest.mark.parametrize(
    "operation",
    get_args(BulkCollectionOperation.model_fields["operation"].annotation),
)
async def test_every_bulk_operation_has_a_handler(
    make_service: Callable[..., CollectionsService], operation: str
) -> None:
    body = BulkCollectionOperation.model_validate(
        {
            "collection_ids": [404],
            "operation": operation,
            "order_type": CollectionOrder.TITLE_ASC,
            "monitored": True,
            "sort_title_format": "{title}",
            "visible_home": True,
            "collection_group": "Films",
        }
    )
    result = await make_service().bulk.run(body)
    assert [*result.errors, *result.collection_ids] == [404]


async def test_a_source_two_conditions_name_is_read_once(
    manager: Manager, monkeypatch: pytest.MonkeyPatch
) -> None:
    reads: list[str] = []

    async def tmdb_ids(identifier: str, _media_type: MediaType) -> list[int]:
        reads.append(identifier)
        return [11]

    monkeypatch.setattr(manager.lists, "tmdb_ids", tmdb_ids)
    condition = SourceCondition(source=MdblistSource(identifiers=["person/list"]))
    criteria = FilterGroup(
        conditions=[condition], groups=[FilterGroup(conditions=[condition])]
    )

    preview = await manager.service.discovery.preview(
        CollectionPreviewRequest(rule=library_rule(criteria=criteria))
    )

    assert reads == ["person/list"]
    assert [library.member_count for library in preview.libraries] == [1]


@pytest.mark.parametrize("on_server", [True, False])
async def test_replacing_or_forgetting_a_theme_leaves_the_collections_queued_art(
    make_service: Callable[..., CollectionsService],
    db_session: AsyncSession,
    *,
    database: Database,
    on_server: bool,
) -> None:
    await _collection(db_session, **({} if on_server else {"server_id": None}))
    downloads = idle_downloads()
    art = JobTarget(ServerAsset.POSTER, "https://a.test/a", collection_id=1)
    theme = JobTarget(ServerAsset.THEME, "VENZKx1iFzA", collection_id=1)
    async with database.write_session() as session:
        for target in (theme, art):
            downloads.queue_job(session, target, "Saga")
    themes = make_service(downloads=downloads).themes

    if on_server:
        await themes.remove(1, AssetRemoval())
    else:
        await themes.queue(1, SetCollectionThemeRequest(youtube_id="abcDEF123_4"))

    assert queued_targets(downloads) == [art]
