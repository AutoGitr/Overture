"""Collection theme download queue and processing tests."""

lazy from collections.abc import Callable, Collection
lazy from functools import partial
lazy from pathlib import Path
lazy from typing import Any, cast, override

lazy import pytest
lazy from sqlmodel.ext.asyncio.session import AsyncSession

lazy from overture.config import Settings
lazy from overture.db.ledger import (
    ContentFacts,
    missing_deliveries,
    record_content,
    select_theme,
)
lazy from overture.db.models.media_collection import MediaCollection
lazy from overture.db.session import Database
lazy from overture.domain import (
    AssetStatus,
    MediaType,
    ServerAsset,
    ServerType,
    ThemeIdSource,
    ThemeRunSource,
)
lazy from overture.media_servers.emby.provider import EmbyProvider
lazy from overture.media_servers.errors import MediaServerError
lazy from overture.media_servers.jellyfin.provider import JellyfinProvider
lazy from overture.media_servers.plex.collections import PlexCollections
lazy from overture.media_servers.plex.provider import PlexProvider
lazy from overture.repositories.collections import CollectionRepository
lazy from overture.services.collection_policy.delivery import CollectionDelivery
lazy from overture.services.collection_policy.locks import collection_lock
lazy from overture.services.collection_policy.themes import (
    collection_theme_unavailable,
    collection_themes_unavailable,
    theme_found_by,
)
lazy from overture.services.downloads.queue import JobTarget
lazy from overture.services.storage.content import Chosen, Content
lazy from overture.utils.errors import ConflictError, NotFoundError
lazy from overture.utils.hashing import compute_bytes_hash
lazy from overture.utils.locks import KeyedLock
lazy from tests.helpers.asset_run_helpers import make_asset_runs
lazy from tests.helpers.collection_helpers import server_copy, stored_collection
lazy from tests.helpers.factories import (
    catalog_entry,
    server_ref,
    theme_audio,
    theme_of,
)
lazy from tests.helpers.media_servers import TEST_SERVER_ID, configure, server_of
lazy from tests.helpers.runtime_helpers import (
    Downloads,
    NoopProviderRegistry,
    RecordingPublisher,
    make_downloads,
    make_theme_handler,
)
lazy from tests.helpers.waits import waits_for

SAGA_THEME = JobTarget(ServerAsset.THEME, "VENZKx1iFzA", collection_id=1)


class Resolver:
    def __init__(self) -> None:
        self.downloaded: list[str] = []

    async def download_audio(
        self,
        youtube_id: str,
        min_duration: int = 30,
        max_duration: int = 300,
        progress_callback: object = None,
        *,
        normalize_loudness: bool = False,
    ) -> tuple[Content, str | None]:
        del min_duration, max_duration, progress_callback, normalize_loudness
        self.downloaded.append(youtube_id)
        return theme_audio(b"mp3", "collection-fp", 123), "YouTube Theme"


async def _listed_collection(
    database: Database, server_path: str | None = None
) -> None:
    async with database.write_session() as session:
        session.add(
            stored_collection(
                server_item_id="collection-1",
                media_type=MediaType.MOVIE,
                title="Collection",
                server_path=server_path,
            )
        )


@pytest.fixture
def downloads_of(app_config: Settings, database: Database) -> Callable[..., Downloads]:
    return partial(
        make_downloads,
        youtube_resolver=cast("Any", Resolver()),
        app_config=app_config,
        database=database,
    )


@pytest.mark.parametrize("upload_fails", [False, True])
async def test_process_job_persists_complete_collection_theme_provenance(
    downloads_of: Callable[..., Downloads],
    db_session: AsyncSession,
    *,
    app_config: Settings,
    database: Database,
    upload_fails: bool,
) -> None:
    class Themes(PlexCollections):
        @override
        async def upload(self, server_item_id: str, mp3_bytes: bytes) -> str:
            if upload_fails:
                raise MediaServerError("Plex rejected the collection theme upload")
            return "/themes/uploaded"

    await _listed_collection(database)
    provider = _provider(PlexProvider, app_config)
    provider.collections = Themes(provider)
    publisher = RecordingPublisher()
    downloads = downloads_of(publisher, provider=provider)
    download = await downloads.run(SAGA_THEME)

    row = await CollectionRepository(db_session).get(1)
    assert row is not None
    if upload_fails:
        assert theme_of(row).youtube_id is None
        assert download.ended.result().reason == (
            "download failed: Plex rejected the collection theme upload"
        )
        assert publisher.events[-1][0] == "download.failed"
        return
    assert theme_of(row).youtube_id == "VENZKx1iFzA"
    assert theme_of(row).youtube_title == "YouTube Theme"
    assert theme_of(row).youtube_duration == 123
    assert server_ref(row, ServerAsset.THEME) == "/themes/uploaded"
    assert theme_of(row).status is AssetStatus.COMPLETE
    assert publisher.events[-2] == (
        "collection.updated",
        {"collection_id": 1, "titles": False},
    )


@pytest.mark.parametrize("refresh_fails", [False, True])
async def test_jellyfin_collection_theme_is_written_to_the_boxset_folder(
    downloads_of: Callable[..., Downloads],
    tmp_path: Path,
    db_session: AsyncSession,
    refresh_fails: bool,
    *,
    app_config: Settings,
    database: Database,
) -> None:
    """The theme is recorded once written, whether or not Jellyfin then refreshes."""
    refreshed: list[str] = []

    class Provider(JellyfinProvider):
        @override
        async def refresh_item(
            self, item_id: str, *, unlock: Collection[ServerAsset]
        ) -> None:
            refreshed.append(item_id)
            if refresh_fails:
                raise MediaServerError("Jellyfin is not answering")

    folder = tmp_path / "Star Wars [boxset]"
    folder.mkdir()
    configure(app_config, type=ServerType.JELLYFIN, collections_path=tmp_path)
    # Jellyfin names its own path for the folder; only the name carries over.
    await _listed_collection(database, "/config/data/collections/Star Wars [boxset]")
    downloads = downloads_of(
        RecordingPublisher(),
        provider=Provider(
            server=server_of(app_config, Provider.server_type),
            server_id=TEST_SERVER_ID,
            app_config=app_config,
        ),
    )
    await downloads.run(SAGA_THEME)

    assert (folder / "theme.mp3").read_bytes() == b"mp3"
    assert refreshed == ["collection-1"]
    row = await CollectionRepository(db_session).get(1)
    assert row is not None
    assert theme_of(row).youtube_id == "VENZKx1iFzA"
    stat = (folder / "theme.mp3").stat()
    assert server_ref(row, ServerAsset.THEME) is None
    [folder_copy] = theme_of(row).deliveries
    assert folder_copy.observed_hash == theme_of(row).content_hash is not None
    assert theme_of(row).fingerprint == "collection-fp"
    assert folder_copy.fingerprint == "collection-fp"
    assert (folder_copy.file_size, folder_copy.file_mtime_ns) == (
        stat.st_size,
        stat.st_mtime_ns,
    )


async def test_jellyfin_collection_theme_needs_the_collections_path(
    downloads_of: Callable[..., Downloads], *, app_config: Settings, database: Database
) -> None:
    await _listed_collection(database, "/data/Star Wars [boxset]")
    downloads = downloads_of(
        RecordingPublisher(),
        provider=JellyfinProvider(
            server=server_of(app_config, ServerType.JELLYFIN),
            server_id=TEST_SERVER_ID,
            app_config=app_config,
        ),
    )
    download = await downloads.run(SAGA_THEME)

    assert download.ended.result().reason == (
        "download failed: "
        "Set MEDIA_SERVER_JELLYFIN_COLLECTIONS_PATH to store collection themes"
    )


async def test_a_jellyfin_folder_without_its_theme_file_is_found(
    downloads_of: Callable[..., Downloads],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    app_config: Settings,
    database: Database,
) -> None:
    class Provider(JellyfinProvider):
        @override
        async def refresh_item(
            self, item_id: str, *, unlock: Collection[ServerAsset]
        ) -> None:
            del item_id, unlock

    folder = tmp_path / "Star Wars [boxset]"
    folder.mkdir()
    configure(app_config, type=ServerType.JELLYFIN, collections_path=tmp_path)
    await _listed_collection(database, "/config/data/collections/Star Wars [boxset]")
    publisher = RecordingPublisher()
    provider = Provider(
        server=server_of(app_config, Provider.server_type),
        server_id=TEST_SERVER_ID,
        app_config=app_config,
    )
    downloads = downloads_of(publisher, provider=provider)
    await downloads.run(SAGA_THEME)
    runs = make_asset_runs(
        provider_registry=NoopProviderRegistry(provider),
        app_config=app_config,
        database=database,
    )

    async with database.read_session() as session:
        row = await CollectionRepository(session).get(1)
    assert row is not None
    assert not missing_deliveries(theme_of(row))

    publisher.events.clear()
    original_write_session = database.write_session

    def fail_write() -> Any:
        raise AssertionError("an unchanged file must not open write_session")

    monkeypatch.setattr(database, "write_session", fail_write)
    unchanged = await runs.refresh_theme_folder(row, publisher)
    assert not missing_deliveries(theme_of(unchanged))
    assert publisher.events == []

    monkeypatch.setattr(database, "write_session", original_write_session)
    (folder / "theme.mp3").unlink()
    refreshed = await runs.refresh_theme_folder(row, publisher)
    assert missing_deliveries(theme_of(refreshed))
    assert publisher.events == [
        ("collection.updated", {"collection_id": 1, "titles": False})
    ]


@pytest.mark.parametrize("file_intact", [True, False])
async def test_a_theme_is_sent_again_from_the_file_held_or_else_its_video(
    tmp_path: Path,
    *,
    app_config: Settings,
    database: Database,
    file_intact: bool,
) -> None:
    class Provider(JellyfinProvider):
        @override
        async def refresh_item(
            self, item_id: str, *, unlock: Collection[ServerAsset]
        ) -> None:
            del item_id, unlock

    folder = tmp_path / "Saga [boxset]"
    folder.mkdir()
    configure(app_config, type=ServerType.JELLYFIN, collections_path=tmp_path)
    await _listed_collection(database, "/config/data/collections/Saga [boxset]")
    publisher = RecordingPublisher()
    registry = NoopProviderRegistry(
        Provider(
            server=server_of(app_config, Provider.server_type),
            server_id=TEST_SERVER_ID,
            app_config=app_config,
        )
    )
    async with database.write_session() as session:
        row = await CollectionRepository(session).get(1)
        assert row is not None
        select_theme(
            row, "VENZKx1iFzA", source=ThemeIdSource.DOWNLOAD, title=None, duration=None
        )
        record_content(
            row, ServerAsset.THEME, ContentFacts(compute_bytes_hash(b"mp3"), "fp")
        )
        session.add(row)
    resolver = Resolver()
    (folder / "theme.mp3").write_bytes(b"mp3" if file_intact else b"changed")
    locks = KeyedLock[int | str]()
    handler = make_theme_handler(
        resolver,
        provider_registry=registry,
        publisher=publisher,
        asset_locks=locks,
        database=database,
    )
    await waits_for(locks, collection_lock(1), handler.reupload(1))

    assert resolver.downloaded == ([] if file_intact else ["VENZKx1iFzA"])
    assert (folder / "theme.mp3").read_bytes() == b"mp3"
    async with database.read_session() as session:
        row = await CollectionRepository(session).get(1)
    assert row is not None
    assert not missing_deliveries(theme_of(row))
    assert publisher.names() == ["collection.updated"]


def _provider[ProviderT: EmbyProvider | JellyfinProvider | PlexProvider](
    provider: type[ProviderT], app_config: Settings
) -> ProviderT:
    return provider(
        server=server_of(app_config, provider.server_type),
        server_id=TEST_SERVER_ID,
        app_config=app_config,
    )


def test_servers_that_keep_no_collection_theme_say_why(app_config: Settings) -> None:
    emby = _provider(EmbyProvider, app_config)
    jellyfin = _provider(JellyfinProvider, app_config)

    assert collection_themes_unavailable([emby, jellyfin]) == (
        "Emby does not support collection themes"
    )
    reason = collection_themes_unavailable([jellyfin])
    assert reason is not None
    assert reason.endswith("to store collection themes")


async def test_a_copy_on_a_server_no_longer_configured_takes_no_theme(
    app_config: Settings,
) -> None:
    row = stored_collection(id=1, title="Saga", server_item_id="c1")
    row.copies[0].server_id = 2
    registry = NoopProviderRegistry(_provider(PlexProvider, app_config))

    assert await collection_theme_unavailable(row, provider_registry=registry) == (
        "None of the servers holding the collection can store its theme"
    )


async def test_an_inactive_collection_takes_no_theme(
    app_config: Settings, database: Database
) -> None:
    async with database.write_session() as session:
        session.add(stored_collection(id=1, title="Saga"))
    publisher = RecordingPublisher()

    delivery = CollectionDelivery(
        provider_registry=NoopProviderRegistry(_provider(PlexProvider, app_config)),
        publisher=publisher,
        database=database,
    )

    with pytest.raises(ConflictError, match="is inactive"):
        await delivery.send(1, ServerAsset.THEME, Chosen(theme_audio()))
    assert publisher.events == []


async def test_a_theme_sent_to_a_collection_deleted_meanwhile_is_not_recorded(
    app_config: Settings, database: Database
) -> None:
    class Themes(PlexCollections):
        @override
        async def upload(self, server_item_id: str, mp3_bytes: bytes) -> str:
            async with database.write_session() as session:
                await session.delete(await session.get_one(MediaCollection, 1))
            return "/themes/uploaded"

    await _listed_collection(database)
    provider = _provider(PlexProvider, app_config)
    provider.collections = Themes(provider)
    publisher = RecordingPublisher()
    delivery = CollectionDelivery(
        provider_registry=NoopProviderRegistry(provider),
        publisher=publisher,
        database=database,
    )

    with pytest.raises(NotFoundError, match="Collection not found"):
        await delivery.send(1, ServerAsset.THEME, Chosen(theme_audio()))
    assert publisher.events == []


async def test_a_theme_is_not_sent_again_without_a_collection_or_a_video(
    app_config: Settings, database: Database
) -> None:
    async def delete_meanwhile() -> None:
        async with database.write_session() as session:
            await session.delete(await session.get_one(MediaCollection, 1))

    class Deleting(Resolver):
        @override
        async def download_audio(
            self, *args: Any, **options: Any
        ) -> tuple[Content, str | None]:
            audio = await super().download_audio(*args, **options)
            await delete_meanwhile()
            return audio

    class Themes(PlexCollections):
        @override
        async def upload(self, server_item_id: str, mp3_bytes: bytes) -> str:
            return "/themes/uploaded"

    provider = _provider(PlexProvider, app_config)
    provider.collections = Themes(provider)

    async def reupload() -> None:
        handler = make_theme_handler(Deleting(), provider, database=database)
        await handler.reupload(1)

    with pytest.raises(NotFoundError, match="Collection not found"):
        await reupload()
    await _listed_collection(database)
    with pytest.raises(ConflictError, match="no theme to send"):
        await reupload()
    async with database.write_session() as session:
        row = await session.get_one(MediaCollection, 1)
        select_theme(
            row,
            "abcDEF123_4",
            source=ThemeIdSource.SELECTION,
            title=None,
            duration=None,
        )
    with pytest.raises(NotFoundError, match="Collection not found"):
        await reupload()


async def test_a_collection_theme_is_credited_to_the_catalog_that_lists_it(
    db_session: AsyncSession,
) -> None:
    db_session.add(
        catalog_entry(
            "collection",
            tmdb_id=10,
            title="Saga",
            youtube_id_overturedb="o" * 11,
            youtube_id_themerrdb="t" * 11,
        )
    )
    await db_session.commit()
    listed = stored_collection(id=1, tmdb_collection_id=10)

    for row, video, source in (
        (listed, "t" * 11, ThemeRunSource.THEMERRDB),
        (listed, "o" * 11, ThemeRunSource.OVERTUREDB),
        (listed, "x" * 11, ThemeRunSource.YOUTUBE_SEARCH),
        (
            stored_collection(id=2, tmdb_collection_id=11),
            "t" * 11,
            ThemeRunSource.YOUTUBE_SEARCH,
        ),
        (stored_collection(id=3), "t" * 11, ThemeRunSource.YOUTUBE_SEARCH),
    ):
        assert await theme_found_by(db_session, row, video) is source


@pytest.mark.parametrize(
    ("again", "refused"), [(False, "shows"), (True, "shows"), (True, "movies")]
)
async def test_a_copy_that_took_the_theme_before_another_failed_is_recorded(
    downloads_of: Callable[..., Downloads],
    *,
    app_config: Settings,
    database: Database,
    again: bool,
    refused: str,
) -> None:
    """The theme is recorded where it plays, whether newly chosen or sent again."""

    class Themes(PlexCollections):
        @override
        async def upload(self, server_item_id: str, mp3_bytes: bytes) -> str:
            if server_item_id == refused:
                raise MediaServerError("Plex rejected the collection theme upload")
            return "/themes/uploaded"

    async with database.write_session() as session:
        row = stored_collection(
            server_item_id="movies",
            media_type=MediaType.MOVIE,
            title="Collection",
        )
        row.copies.append(server_copy("1:shows", "shows", media_type=MediaType.SHOW))
        if again:
            select_theme(
                row,
                "VENZKx1iFzA",
                source=ThemeIdSource.DOWNLOAD,
                title=None,
                duration=None,
            )
        session.add(row)
    publisher = RecordingPublisher()
    provider = _provider(PlexProvider, app_config)
    provider.collections = Themes(provider)
    downloads = downloads_of(publisher, provider=provider)

    if again:
        with pytest.raises(MediaServerError):
            await downloads.runner.theme_handler.reupload(1)
    else:
        await downloads.run(SAGA_THEME)
        assert publisher.events[-1][0] == "download.failed"

    async with database.read_session() as session:
        saved = await CollectionRepository(session).get(1)
    assert saved is not None
    assert theme_of(saved).youtube_id == "VENZKx1iFzA"
    # The copies are sent to in order, and a refusal ends the round.
    took = refused == "shows"
    assert [
        (copy.server_item_id, copy.observed_ref)
        for copy in theme_of(saved).deliveries
        if copy.observed_ref is not None
    ] == ([("movies", "/themes/uploaded")] if took else [])
    assert ("collection.updated" in publisher.names()) is took
