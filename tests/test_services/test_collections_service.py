"""Coverage for collection listing, theme, matching, monitoring and image actions."""

lazy from collections.abc import Collection
lazy from datetime import date
lazy from pathlib import Path
lazy from typing import Any, get_args, override

lazy import pytest
lazy from fastapi.responses import Response
lazy from sqlmodel.ext.asyncio.session import AsyncSession

lazy from overture.config import Settings
lazy from overture.db.ledger import Destination, delivery, select_art
lazy from overture.db.models.catalog import CatalogCollection
lazy from overture.db.models.media_collection import (
    MediaCollection,
    MediaCollectionMember,
)
lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.session import Database
lazy from overture.domain import (
    ArtType,
    AssetScope,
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
lazy from overture.integrations.mdblist import MDBListClient
lazy from overture.integrations.proxy import ProxyClientManager
lazy from overture.integrations.tmdb import TMDBClient
lazy from overture.media_servers.adapters import ProviderImageRequest
lazy from overture.media_servers.errors import MediaServerError
lazy from overture.media_servers.jellyfin import JellyfinProvider
lazy from overture.media_servers.plex import PlexProvider
lazy from overture.media_servers.plex.provider import (
    PlexCollections,
    PlexCollectionThemes,
)
lazy from overture.repositories.collections import CollectionRepository
lazy from overture.schemas.collections import (
    BulkCollectionOperation,
    SetCollectionThemeRequest,
)
lazy from overture.schemas.common import Status
lazy from overture.schemas.removal import AssetRemoval
lazy from overture.services.art.collection_art import CollectionArtService
lazy from overture.services.collections import reader
lazy from overture.services.collections import service as module
lazy from overture.services.downloads.queue import JobTarget, QueuedJob
lazy from overture.services.downloads.service import DownloadService
lazy from overture.services.needs import AssetNeeds
lazy from overture.utils.art_urls import PublicArtUrl
lazy from overture.utils.errors import PublicServiceError
lazy from overture.utils.locks import KeyedLock
lazy from overture.utils.time import utc_now
lazy from tests.asset_run_helpers import disable_catalog, enable_catalog
lazy from tests.collection_helpers import (
    managing_rule,
    shown_on_server,
    stored_collection,
)
lazy from tests.factories import (
    seed_asset,
    seed_theme,
    server_ref,
    theme_of,
)
lazy from tests.media_servers import TEST_SERVER_ID, configure, server_of
lazy from tests.runtime_helpers import NoopProviderRegistry, make_remover, unused


class RecordedThemes(PlexCollectionThemes):
    """Plex's collection themes, whose deletions are recorded instead of sent."""

    def __init__(self, server: FakePlex) -> None:
        super().__init__(server.client)
        self._server = server

    @override
    async def delete(self, server_item_id: str) -> None:
        if self._server.delete_error:
            raise self._server.delete_error
        self._server.deleted_theme_for.append(server_item_id)


class FakePlex(PlexProvider):
    """A Plex provider that records what it was asked instead of calling Plex."""

    def __init__(
        self, *, app_config: Settings, delete_error: Exception | None = None
    ) -> None:
        super().__init__(
            server=server_of(app_config),
            server_id=TEST_SERVER_ID,
            app_config=app_config,
        )
        self.delete_error = delete_error
        self.deleted_theme_for: list[str] = []
        self.image_requests: list[tuple[str, ArtType, ImageSize | None, str]] = []
        self.collections = PlexCollections(self)
        self.collections.themes = RecordedThemes(self)

    @override
    async def build_collection_image_request(
        self,
        server_item_id: str,
        art_type: ArtType,
        size: ImageSize | None,
        *,
        current_url: str,
    ) -> ProviderImageRequest:
        self.image_requests.append((server_item_id, art_type, size, current_url))
        return ProviderImageRequest(url="https://example.test/img", headers={})


class FakeDownloads(DownloadService):
    """Records the targets queued."""

    def __init__(self) -> None:
        self.targets: list[JobTarget] = []
        self._asset_locks = KeyedLock[int | str]()

    @property
    @override
    def asset_locks(self) -> KeyedLock[int | str]:
        return self._asset_locks

    @override
    async def queue_job(
        self, session: AsyncSession, target: JobTarget, *, supersede: bool = True
    ) -> QueuedJob:
        self.targets.append(target)
        return QueuedJob("job-1", created=True)

    @override
    async def cancel_assets(self, session: AsyncSession, scope: AssetScope) -> None:
        pass

    @override
    async def committed(self, session: AsyncSession) -> None:
        pass


class FakePublisher:
    def __init__(self) -> None:
        self.broadcasts: list[tuple[str, Any]] = []

    async def broadcast(self, event: str, payload: Any = None, **_kwargs: Any) -> None:
        self.broadcasts.append((event, payload))

    async def broadcast_built(self, builder: Any) -> bool:
        raise AssertionError("Collections broadcast their events directly")


def _service(
    *,
    app_config: Settings,
    database: Database,
    provider: Any | None = None,
    publisher: FakePublisher | None = None,
    downloads: FakeDownloads | None = None,
    supported: bool = True,
) -> module.CollectionsService:
    registry = NoopProviderRegistry(
        provider or FakePlex(app_config=app_config), collections=supported
    )
    return module.CollectionsService(
        needs=AssetNeeds(database=database, provider_registry=registry),
        tmdb=unused(TMDBClient),
        mdblist=unused(MDBListClient),
        remover=make_remover(
            provider or FakePlex(app_config=app_config),
            app_config=app_config,
            database=database,
        ),
        art=unused(CollectionArtService),
        database=database,
        provider_registry=registry,
        publisher=publisher or FakePublisher(),
        downloads=downloads or FakeDownloads(),
        proxy_clients=unused(ProxyClientManager),
        app_config=app_config,
    )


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
        last_synced_at=utc_now(),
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


async def test_every_action_rejects_a_server_without_collections(
    *, app_config: Settings, database: Database
) -> None:
    service = _service(app_config=app_config, database=database, supported=False)
    for call in (
        service.reader.listed(),
        service.reader.get(1),
        service.themes.queue(
            1,
            SetCollectionThemeRequest(youtube_id="a" * 11),
        ),
        service.reader.image(1, ArtType.POSTER, None),
    ):
        with pytest.raises(PublicServiceError) as exc_info:
            await call
        assert exc_info.value.status_code == 400


async def test_list_collections_shows_listed_rows_with_their_catalog_themes(
    db_session: AsyncSession, *, app_config: Settings, database: Database
) -> None:
    await _collection(db_session, "c1", tmdb_collection_id=10)
    await _collection(db_session, "c2", shown={"theme": "/theme/1"})
    # Kept from before the first sync: not shown until a sync lists it.
    db_session.add(
        stored_collection(
            server_item_id="old",
            media_type=MediaType.MOVIE,
        )
    )
    db_session.add(
        CatalogCollection(
            tmdb_id=10, title="Star Wars Collection", youtube_id_overturedb="a" * 11
        )
    )
    await db_session.commit()
    await disable_catalog(db_session)
    service = _service(app_config=app_config, database=database)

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
    db_session: AsyncSession, *, app_config: Settings, database: Database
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
        CatalogCollection(
            tmdb_id=10, title="Star Wars Collection", youtube_id_themerrdb="b" * 11
        )
    )
    await db_session.commit()
    await enable_catalog(db_session)

    detail = await _service(app_config=app_config, database=database).reader.get(1)

    # Members are listed by release, oldest first.
    assert detail.member_ids == [older.id, newer.id]
    assert detail.catalog_title == "Star Wars Collection"
    assert detail.youtube_id_themerrdb == "b" * 11
    assert detail.theme_unavailable is None


async def test_get_collection_raises_404_for_an_unlisted_collection(
    *, app_config: Settings, database: Database
) -> None:
    service = _service(app_config=app_config, database=database)
    with pytest.raises(PublicServiceError) as exc_info:
        await service.reader.get(999)
    assert exc_info.value.status_code == 404


async def test_set_collection_theme_enqueues_job(
    db_session: AsyncSession, *, app_config: Settings, database: Database
) -> None:
    await _collection(db_session)
    downloads = FakeDownloads()
    service = _service(app_config=app_config, database=database, downloads=downloads)

    result = await service.themes.queue(
        1,
        SetCollectionThemeRequest(youtube_id="abcDEF123_4"),
    )

    assert result.job_id == "job-1"
    assert downloads.targets == [
        JobTarget.collection_theme(1, "Collection c1", "abcDEF123_4")
    ]


async def test_an_inactive_collection_keeps_its_theme_for_the_sync_that_restores_it(
    db_session: AsyncSession, *, app_config: Settings, database: Database
) -> None:
    await _collection(db_session, server_id=None)
    downloads = FakeDownloads()
    publisher = FakePublisher()
    service = _service(
        app_config=app_config,
        database=database,
        downloads=downloads,
        publisher=publisher,
    )

    result = await service.themes.queue(
        1, SetCollectionThemeRequest(youtube_id="abcDEF123_4")
    )

    # With no copy to deliver to, the choice is all there is to hold.
    assert result.job_id is None
    assert result.theme.status is AssetStatus.COMPLETE
    assert downloads.targets == []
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
    assert publisher.broadcasts[-1][0] == "collection.updated"


async def test_set_collection_theme_says_why_jellyfin_cannot_store_it(
    db_session: AsyncSession, *, app_config: Settings, database: Database
) -> None:
    await _collection(db_session)
    service = _service(
        app_config=app_config,
        database=database,
        provider=JellyfinProvider(
            server=server_of(app_config, ServerType.JELLYFIN),
            server_id=TEST_SERVER_ID,
            app_config=app_config,
        ),
    )

    with pytest.raises(
        PublicServiceError, match="MEDIA_SERVER_JELLYFIN_COLLECTIONS_PATH"
    ):
        await service.themes.queue(
            1,
            SetCollectionThemeRequest(youtube_id="a" * 11),
        )


async def test_delete_collection_theme_clears_row_and_broadcasts(
    db_session: AsyncSession, *, app_config: Settings, database: Database
) -> None:
    await _collection(db_session, uploaded_theme="/t/1")
    provider = FakePlex(app_config=app_config)
    publisher = FakePublisher()
    service = _service(
        app_config=app_config,
        database=database,
        provider=provider,
        publisher=publisher,
    )

    result = await service.themes.remove(1, AssetRemoval(delete_from_server=True))

    assert result.status is Status.OK
    assert provider.deleted_theme_for == ["c1"]
    row = await CollectionRepository(db_session).get(1)
    assert row is not None
    await db_session.refresh(row)
    assert (theme_of(row).youtube_id, server_ref(row, ServerAsset.THEME)) == (
        None,
        None,
    )
    assert publisher.broadcasts[0] == (
        "collection.updated",
        {"collection_id": 1, "titles": False},
    )


async def test_delete_collection_theme_keeps_the_row_when_the_server_fails(
    db_session: AsyncSession, *, app_config: Settings, database: Database
) -> None:
    await _collection(db_session, uploaded_theme="/t/1")
    service = _service(
        app_config=app_config,
        database=database,
        provider=FakePlex(app_config=app_config, delete_error=MediaServerError("x")),
    )

    with pytest.raises(MediaServerError):
        await service.themes.remove(1, AssetRemoval(delete_from_server=True))

    row = await CollectionRepository(db_session).get(1)
    assert row is not None
    assert theme_of(row).youtube_id == "abcDEF12345"


async def test_monitored_flags_change_only_listed_collections(
    db_session: AsyncSession, *, app_config: Settings, database: Database
) -> None:
    await _collection(db_session, "c1")
    await _collection(db_session, "c2")
    service = _service(app_config=app_config, database=database)

    single = await service.editor.set_monitored(1, monitored=False)
    bulk = await service.editor.bulk_set_monitored([1, 2, 999], monitored=False)

    assert single.monitored is False
    assert bulk.updated == 2
    with pytest.raises(PublicServiceError) as exc_info:
        await service.editor.set_monitored(999, monitored=False)
    assert exc_info.value.status_code == 404


async def test_proxy_collection_image_has_no_season_posters(
    *, app_config: Settings, database: Database
) -> None:
    service = _service(app_config=app_config, database=database)
    with pytest.raises(PublicServiceError) as exc_info:
        await service.reader.image(1, ArtType.SEASON_POSTER, None)
    assert exc_info.value.status_code == 404


async def test_proxy_collection_image_delegates_to_proxy_provider_image(
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    *,
    app_config: Settings,
    database: Database,
) -> None:
    await _collection(
        db_session, shown={"poster": "http://plex/library/collections/c1/composite/5"}
    )
    provider = FakePlex(app_config=app_config)

    async def fake_proxy_provider_image(
        request: ProviderImageRequest, *, proxy_clients: ProxyClientManager
    ) -> Response:
        return Response("sentinel-response")

    monkeypatch.setattr(reader, "proxy_provider_image", fake_proxy_provider_image)
    service = _service(app_config=app_config, database=database, provider=provider)

    result = await service.reader.image(1, ArtType.POSTER, ImageSize.DISPLAY)

    assert result.body == b"sentinel-response"
    assert provider.image_requests == [
        (
            "c1",
            ArtType.POSTER,
            ImageSize.DISPLAY,
            "http://plex/library/collections/c1/composite/5",
        )
    ]
    # Without a background sync saw, the server is not asked for one.
    with pytest.raises(PublicServiceError) as exc_info:
        await service.reader.image(1, ArtType.BACKGROUND, None)
    assert exc_info.value.status_code == 404
    assert len(provider.image_requests) == 1


#: Where a Jellyfin collection keeps its theme file.
FOLDER = Destination(TEST_SERVER_ID, "opaque-id", DeliveryChannel.FILE)


async def test_jellyfin_detail_validates_the_mount_and_deleting_clears_file_facts(
    tmp_path: Path, *, app_config: Settings, database: Database
) -> None:
    refreshed: list[str] = []

    class Jellyfin(JellyfinProvider):
        @override
        async def refresh_item(
            self, item_id: str, *, unlock: Collection[ServerAsset]
        ) -> None:
            refreshed.append(item_id)

    configure(app_config, collections_path=tmp_path)
    async with database.write_session() as session:
        session.add(
            seed_theme(
                stored_collection(
                    id=1,
                    server_item_id="opaque-id",
                    media_type=MediaType.MOVIE,
                    server_path="/config/collections/Saga [boxset]",
                    last_synced_at=utc_now(),
                ),
                "a" * 11,
                file_hash="known",
                file_size=5,
                destination=FOLDER,
            )
        )
        await session.flush()
        session.add(managing_rule(1))
    service = _service(
        app_config=app_config,
        database=database,
        provider=Jellyfin(
            server=server_of(app_config, ServerType.JELLYFIN),
            server_id=TEST_SERVER_ID,
            app_config=app_config,
        ),
    )
    detail = await service.reader.get(1)
    assert not detail.theme_writable
    assert detail.theme_unavailable is not None
    folder = tmp_path / "Saga [boxset]"
    folder.mkdir()
    (folder / "theme.mp3").write_bytes(b"ID3audio")
    assert (await service.reader.get(1)).theme_writable
    await service.themes.remove(1, AssetRemoval(delete_file=True))
    assert not (folder / "theme.mp3").exists()
    assert refreshed == ["opaque-id"]
    async with database.read_session() as session:
        row = await session.get(MediaCollection, 1)
        assert row is not None
        assert theme_of(row).youtube_id is None
        found = delivery(theme_of(row), FOLDER)
        assert found is None or found.observed_hash is None


@pytest.mark.parametrize(
    "operation",
    get_args(BulkCollectionOperation.model_fields["operation"].annotation),
)
async def test_every_bulk_operation_has_a_handler(
    operation: str, *, app_config: Settings, database: Database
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
    result = await _service(app_config=app_config, database=database).bulk.run(body)
    assert list(result.errors) == [404]
