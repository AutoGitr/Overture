"""Removing art and themes: forgetting, deleting local files and server copies."""

lazy from collections.abc import Collection
lazy from pathlib import Path
lazy from types import SimpleNamespace
lazy from typing import Any, override

lazy import pytest
lazy from sqlmodel.ext.asyncio.session import AsyncSession

lazy from overture.config import Settings
lazy from overture.db.ledger import ContentFacts, local_file, read_asset, record_content
lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.models.media_item_copy import SeasonCopy
lazy from overture.db.models.season import Season
lazy from overture.db.session import Database
lazy from overture.domain import ArtType, MediaType, ServerAsset
lazy from overture.media_servers.adapters import ServerTheme
lazy from overture.media_servers.collections import (
    CollectionSupport,
    FolderThemes,
    NoCollectionThemes,
)
lazy from overture.media_servers.errors import MediaServerError
lazy from overture.media_servers.plex.client import PlexClient
lazy from overture.media_servers.plex.provider import PlexCollectionThemes
lazy from overture.runtime import RuntimeServices
lazy from overture.schemas.removal import AssetRemoval, RemovalTarget
lazy from overture.services.removal import AssetRemover
lazy from overture.services.storage import media_files
lazy from overture.services.storage.assets import AssetStorage
lazy from overture.services.storage.media_files import PathTraversalError
lazy from overture.utils.errors import ConflictError
lazy from tests.helpers.collection_helpers import stored_collection
lazy from tests.helpers.factories import (
    JPEG,
    MP3,
    PNG,
    file_hash_of,
    seed_asset,
    seed_theme,
    theme_file_hash,
    theme_of,
)
lazy from tests.helpers.media_servers import TEST_SERVER_ID, served_item
lazy from tests.helpers.runtime_helpers import (
    NoopProviderRegistry,
    RecordingPublisher,
    database_for,
    make_runtime,
    one_session,
    unused,
)


class Server:
    """A media server recording what it is asked to delete and refresh."""

    def __init__(
        self,
        *,
        themes: list[ServerTheme] | None = None,
    ) -> None:
        self.themes = themes or []
        self.deleted_art: list[tuple[str, ArtType]] = []
        self.deleted_themes: list[tuple[str, str | None]] = []
        self.refreshed: list[tuple[str, set[ServerAsset]]] = []

    async def delete_art(self, server_id: str, art_type: ArtType) -> None:
        self.deleted_art.append((server_id, art_type))

    async def get_theme_songs(self, _server_item_id: str) -> list[ServerTheme]:
        return self.themes

    async def delete_theme(self, server_item_id: str, theme_id: str | None) -> None:
        self.deleted_themes.append((server_item_id, theme_id))

    async def refresh_item(
        self, item_id: str, *, unlock: Collection[ServerAsset]
    ) -> None:
        self.refreshed.append((item_id, set(unlock)))


@pytest.mark.parametrize(
    ("name", "data"),
    [
        ("poster.jpg", JPEG),
        ("poster.png", PNG),
        # Servers read an image whatever its extension says.
        ("poster.png", JPEG),
        ("theme.mp3", MP3),
        ("Theme Song.mp3", MP3),
    ],
)
def test_a_managed_image_or_theme_is_deleted(
    tmp_path: Path, name: str, data: bytes
) -> None:
    (tmp_path / name).write_bytes(data)

    assert media_files.delete_file(tmp_path / name, str(tmp_path))
    assert not (tmp_path / name).exists()


@pytest.mark.parametrize(
    ("name", "data"),
    [
        # A file named like art whose bytes are something else stays.
        ("poster.jpg", b"#!/bin/sh"),
        ("theme.mp3", b"RIFFwav"),
        # Nothing but images and themes is ever deleted, whatever it holds.
        ("movie.mkv", JPEG),
        ("notes.mp3", MP3),
    ],
)
def test_anything_else_is_never_deleted(tmp_path: Path, name: str, data: bytes) -> None:
    (tmp_path / name).write_bytes(data)

    with pytest.raises(PathTraversalError):
        media_files.delete_file(tmp_path / name, str(tmp_path))
    assert (tmp_path / name).read_bytes() == data


def test_a_link_or_a_path_outside_the_folder_is_never_deleted(tmp_path: Path) -> None:
    folder, outside = tmp_path / "Movie", tmp_path / "Other"
    folder.mkdir()
    outside.mkdir()
    (outside / "poster.jpg").write_bytes(JPEG)
    (folder / "background.jpg").symlink_to(outside / "poster.jpg")

    for path in (folder / "background.jpg", folder / ".." / "Other" / "poster.jpg"):
        with pytest.raises(PathTraversalError):
            media_files.delete_file(path, str(folder))
    assert (outside / "poster.jpg").read_bytes() == JPEG
    assert not media_files.delete_file(folder / "poster.jpg", str(folder))


def _media_folder(folder: Path) -> None:
    folder.mkdir()
    (folder / "poster.jpg").write_bytes(JPEG)
    (folder / "theme.mp3").write_bytes(MP3)
    (folder / "movie.mkv").write_bytes(b"video")


async def _item(db_session: AsyncSession, folder: Path, **fields: Any) -> MediaItem:
    _media_folder(folder)
    item = seed_theme(
        served_item(
            id=1,
            media_type=MediaType.MOVIE,
            title="Movie",
            folder_path=str(folder),
            server_item_id="srv-1",
            **fields,
        ),
        "abcDEF123_4",
        file_hash="theme",
        file_size=len(MP3),
        file_mtime_ns=1,
    )
    seed_asset(
        item,
        ArtType.POSTER,
        url="https://image.tmdb.org/t/p/original/p.jpg",
        file_hash="poster",
        file_mtime_ns=1,
        file_size=len(JPEG),
    )
    db_session.add(item)
    await db_session.commit()
    return item


def _runtime(
    tmp_path: Path, db_session: AsyncSession, server: Server, app_config: Settings
) -> RuntimeServices:
    return make_runtime(
        config_dir=tmp_path / "config",
        provider_registry=NoopProviderRegistry(server),
        app_config=app_config,
        database=database_for(one_session(db_session)),
    )


async def test_options_say_what_each_choice_would_remove(
    tmp_path: Path, db_session: AsyncSession, app_config: Settings
) -> None:
    await _item(db_session, tmp_path / "Movie")
    runtime = _runtime(tmp_path, db_session, Server(), app_config)

    poster = await runtime.remover.options(
        RemovalTarget(asset=ArtType.POSTER, item_ids=[1])
    )
    assert (poster.forget.count, poster.delete_file.count) == (1, 1)
    assert poster.delete_from_server.count == 1
    background = await runtime.remover.options(
        RemovalTarget(asset=ArtType.BACKGROUND, item_ids=[1])
    )
    assert background.forget.unavailable == "Nothing is selected"
    assert background.delete_file.unavailable == "There is no local file"


async def test_deleting_art_removes_the_file_and_the_server_copy_and_keeps_the_rest(
    tmp_path: Path, db_session: AsyncSession, app_config: Settings
) -> None:
    folder = tmp_path / "Movie"
    await _item(db_session, folder)
    server = Server()
    runtime = _runtime(tmp_path, db_session, server, app_config)

    await runtime.art.remove(
        1,
        ArtType.POSTER,
        AssetRemoval(forget=False, delete_file=True, delete_from_server=True),
    )

    assert not (folder / "poster.jpg").exists()
    assert (folder / "movie.mkv").read_bytes() == b"video"
    assert (folder / "theme.mp3").read_bytes() == MP3
    assert server.deleted_art == [("srv-1", ArtType.POSTER)]
    assert server.refreshed == [("srv-1", {ServerAsset.POSTER})]
    item = await db_session.get(MediaItem, 1)
    assert item is not None
    await db_session.refresh(item)
    slot = read_asset(item, ServerAsset.POSTER)
    # The selection was kept: only the file and the server's copy went.
    assert (slot.url, file_hash_of(slot)) == (
        "https://image.tmdb.org/t/p/original/p.jpg",
        None,
    )


async def test_a_server_that_cannot_refresh_leaves_the_removal_done(
    tmp_path: Path, db_session: AsyncSession, app_config: Settings
) -> None:
    class Unreachable(Server):
        server = SimpleNamespace(title="Plex")

        @override
        async def refresh_item(
            self, item_id: str, *, unlock: Collection[ServerAsset]
        ) -> None:
            raise MediaServerError("No answer")

    folder = tmp_path / "Movie"
    await _item(db_session, folder)
    publisher = RecordingPublisher()
    runtime = make_runtime(
        config_dir=tmp_path / "config",
        provider_registry=NoopProviderRegistry(Unreachable()),
        events=publisher,
        app_config=app_config,
        database=database_for(one_session(db_session)),
    )

    await runtime.art.remove(1, ArtType.POSTER, AssetRemoval(delete_file=True))

    assert not (folder / "poster.jpg").exists()
    assert [event for event, _ in publisher.events] == ["library.item.upserted"]


async def test_deleting_a_theme_removes_only_mp3_theme_songs(
    tmp_path: Path, db_session: AsyncSession, app_config: Settings
) -> None:
    folder = tmp_path / "Movie"
    await _item(db_session, folder)
    server = Server(
        themes=[
            ServerTheme(id="t1", path="/media/Movie/theme.mp3"),
            ServerTheme(id="t2", path="/media/Movie/theme-music/song.flac"),
        ]
    )
    runtime = _runtime(tmp_path, db_session, server, app_config)

    await runtime.themes.remove(
        1, AssetRemoval(delete_file=True, delete_from_server=True)
    )

    assert not (folder / "theme.mp3").exists()
    assert server.deleted_themes == [("srv-1", "t1")]
    assert server.refreshed == [("srv-1", {ServerAsset.THEME})]
    item = await db_session.get(MediaItem, 1)
    assert item is not None
    await db_session.refresh(item)
    assert (theme_of(item).youtube_id, theme_file_hash(item)) == (None, None)


async def test_a_theme_the_server_deletes_with_its_file_is_recorded_gone(
    tmp_path: Path, db_session: AsyncSession, app_config: Settings
) -> None:
    folder = tmp_path / "Movie"
    await _item(db_session, folder)

    class Jellyfin(Server):
        """Deleting a theme song deletes its file in the media folder."""

        @override
        async def delete_theme(self, server_item_id: str, theme_id: str | None) -> None:
            await super().delete_theme(server_item_id, theme_id)
            (folder / "theme.mp3").unlink()

    server = Jellyfin(themes=[ServerTheme(id="t1", path="/media/Movie/theme.mp3")])
    runtime = _runtime(tmp_path, db_session, server, app_config)

    await runtime.themes.remove(1, AssetRemoval(forget=False, delete_from_server=True))

    item = await db_session.get(MediaItem, 1)
    assert item is not None
    await db_session.refresh(item)
    assert theme_file_hash(item) is None


async def test_art_the_server_deletes_with_its_file_is_recorded_gone(
    tmp_path: Path, db_session: AsyncSession, app_config: Settings
) -> None:
    folder = tmp_path / "Movie"
    await _item(db_session, folder)

    class Jellyfin(Server):
        """Artwork saved into media folders goes with the image."""

        @override
        async def delete_art(self, server_id: str, art_type: ArtType) -> None:
            await super().delete_art(server_id, art_type)
            (folder / "poster.jpg").unlink()

    runtime = _runtime(tmp_path, db_session, Jellyfin(), app_config)

    await runtime.art.remove(
        1, ArtType.POSTER, AssetRemoval(forget=False, delete_from_server=True)
    )

    item = await db_session.get(MediaItem, 1)
    assert item is not None
    await db_session.refresh(item)
    assert local_file(read_asset(item, ServerAsset.POSTER)) is None


async def test_overtures_own_file_goes_before_the_server_is_asked_to_delete(
    tmp_path: Path, db_session: AsyncSession, app_config: Settings
) -> None:
    folder = tmp_path / "Movie"
    await _item(db_session, folder)

    class ReadOnlyServer(Server):
        """Deleting an image deletes its file, which a read-only mount refuses."""

        @override
        async def delete_art(self, server_id: str, art_type: ArtType) -> None:
            if (folder / "poster.jpg").exists():
                raise MediaServerError("Jellyfin returned an unsuccessful response")
            await super().delete_art(server_id, art_type)

    server = ReadOnlyServer()
    runtime = _runtime(tmp_path, db_session, server, app_config)

    await runtime.art.remove(
        1, ArtType.POSTER, AssetRemoval(delete_file=True, delete_from_server=True)
    )

    assert server.deleted_art == [("srv-1", ArtType.POSTER)]


async def test_a_season_poster_is_deleted_from_the_servers_season(
    tmp_path: Path, db_session: AsyncSession, app_config: Settings
) -> None:
    show = served_item(
        id=1, media_type=MediaType.SHOW, title="Show", server_item_id="srv-1"
    )
    db_session.add(show)
    season = Season(id=5, media_item_id=1, season_num=1)
    db_session.add(season)
    await db_session.flush()
    db_session.add(
        SeasonCopy(season_id=5, server_id=TEST_SERVER_ID, server_item_id="season-1")
    )
    await db_session.commit()
    server = Server()
    runtime = _runtime(tmp_path, db_session, server, app_config)

    await runtime.remover.delete_item_art_on_server([season], ArtType.SEASON_POSTER)

    assert server.deleted_art == [("season-1", ArtType.SEASON_POSTER)]


@pytest.mark.parametrize(
    ("themes", "file", "on_server"),
    [
        (
            [PlexCollectionThemes(unused(PlexClient))],
            "Plex keeps collection themes itself: delete it from the server",
            None,
        ),
        (
            [FolderThemes()],
            None,
            "Jellyfin plays the theme from the collection's folder: delete the file",
        ),
        (
            [NoCollectionThemes()],
            "Emby keeps no collection themes",
            "Emby keeps no collection themes",
        ),
        ([FolderThemes(), PlexCollectionThemes(unused(PlexClient))], None, None),
    ],
)
async def test_where_collection_themes_go_follows_the_servers(
    *,
    app_config: Settings,
    database: Database,
    themes: list[CollectionSupport],
    file: str | None,
    on_server: str | None,
) -> None:
    class Registry(NoopProviderRegistry):
        @override
        def collection_providers(self) -> list[Any]:
            return [
                SimpleNamespace(collections=SimpleNamespace(themes=each))
                for each in themes
            ]

    remover = AssetRemover(
        asset_storage=AssetStorage(app_config=app_config),
        provider_registry=Registry(object()),
        database=database,
    )
    async with database.write_session() as session:
        row = stored_collection(
            id=1, server_item_id="c1", media_type=MediaType.MOVIE, title="Saga"
        )
        record_content(row, ServerAsset.THEME, ContentFacts("hash"))
        session.add(row)

    options = await remover.options(RemovalTarget(asset="theme", collection_ids=[1]))

    reasons = (
        options.delete_file.unavailable,
        options.delete_from_server.unavailable,
    )
    assert reasons == (
        file or "There is no local file",
        on_server or "The media server has no copy",
    )
    for reason, deleting in (
        (file, remover.delete_collection_theme_file(Path("/gone"), Path("/gone"))),
        (on_server, remover.delete_collection_theme(row, set())),
    ):
        if reason is None:
            deleting.close()
            continue
        with pytest.raises(ConflictError, match=reason):
            await deleting


async def test_removal_options_count_one_season_or_the_whole_show(
    tmp_path: Path, db_session: AsyncSession, app_config: Settings
) -> None:
    show = served_item(id=1, media_type=MediaType.SHOW, title="Show")
    db_session.add(show)
    for number in (1, 2):
        season = Season(id=number, media_item_id=1, season_num=number)
        seed_asset(season, ArtType.SEASON_POSTER, url="https://images.test/s.jpg")
        db_session.add(season)
    await db_session.commit()
    remover = _runtime(tmp_path, db_session, Server(), app_config).remover

    for season_id in (None, 2):
        options = await remover.options(
            RemovalTarget(
                asset=ArtType.SEASON_POSTER, item_ids=[1], season_id=season_id
            )
        )
        assert options.forget.count == 1
    missing = await remover.options(
        RemovalTarget(asset=ArtType.SEASON_POSTER, item_ids=[1], season_id=9)
    )
    assert missing.forget.count == 0


async def test_only_the_owners_with_a_local_image_lose_one(
    tmp_path: Path, db_session: AsyncSession, app_config: Settings
) -> None:
    folder = tmp_path / "Show"
    folder.mkdir()
    (folder / "season01-poster.jpg").write_bytes(JPEG)
    remover = _runtime(tmp_path, db_session, Server(), app_config).remover
    show = MediaItem(
        id=1, media_type=MediaType.SHOW, title="Show", folder_path=str(folder)
    )
    seasons = [
        Season(id=number, media_item_id=1, season_num=number) for number in (1, 2)
    ]

    assert await remover.delete_item_art_files(
        show, seasons, ArtType.SEASON_POSTER
    ) == [seasons[0]]
    show.folder_path = None
    assert not await remover.delete_item_art_files(show, seasons, ArtType.SEASON_POSTER)


async def test_a_server_that_keeps_no_theme_uploads_is_left_alone(
    app_config: Settings, database: Database
) -> None:
    class Registry(NoopProviderRegistry):
        @override
        def collection_providers(self) -> list[Any]:
            uploads = PlexCollectionThemes(unused(PlexClient))
            return [SimpleNamespace(collections=SimpleNamespace(themes=uploads))]

    folders = SimpleNamespace(collections=SimpleNamespace(themes=FolderThemes()))
    remover = AssetRemover(
        asset_storage=AssetStorage(app_config=app_config),
        provider_registry=Registry(folders),
        database=database,
    )
    row = stored_collection(
        id=1, server_item_id="c1", media_type=MediaType.MOVIE, title="Saga"
    )

    deleted: set[tuple[int, str]] = set()
    await remover.delete_collection_theme(row, deleted)

    assert not deleted


async def test_collection_art_can_be_forgotten_though_no_file_holds_it(
    tmp_path: Path, db_session: AsyncSession, app_config: Settings
) -> None:
    row = stored_collection(id=1, title="Saga")
    seed_asset(row, ArtType.BACKGROUND, url="https://images.test/b.jpg")
    db_session.add(row)
    await db_session.commit()
    remover = _runtime(tmp_path, db_session, Server(), app_config).remover

    options = await remover.options(
        RemovalTarget(asset=ArtType.BACKGROUND, collection_ids=[1])
    )

    assert options.forget.count == 1
    assert options.delete_file.unavailable is not None
