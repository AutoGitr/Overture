"""Local theme presence reconciliation coverage."""

lazy import asyncio
lazy from pathlib import Path
lazy from unittest.mock import AsyncMock

lazy import pytest
lazy from sqlmodel.ext.asyncio.session import AsyncSession

lazy from overture.config import Settings
lazy from overture.db.ledger import clear_selection
lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.session import Database
lazy from overture.domain import MediaType, ServerAsset, ThemeIdSource
lazy from overture.services.local_assets.theme import refresh_theme
lazy from overture.services.storage.assets import AssetStorage, FolderListing
lazy from overture.utils.audio import ThemeAudioMetadata
lazy from overture.utils.hashing import compute_file_hash
lazy from tests.helpers.factories import (
    seed_theme,
    theme_file,
    theme_file_hash,
    theme_of,
)
lazy from tests.helpers.runtime_helpers import make_local_assets


async def _refresh(item_id: int, storage: AssetStorage, database: Database) -> bool:
    """Refresh the theme of the item as it is stored now."""
    async with database.read_session() as session:
        item = await session.get(MediaItem, item_id)
    assert item is not None
    return await refresh_theme(item, storage, database, listing=FolderListing())


async def test_reconcile_local_theme_files_tracks_additions_and_removals(
    db_session: AsyncSession,
    tmp_path: Path,
    *,
    app_config: Settings,
    database: Database,
) -> None:
    added_folder = tmp_path / "Added"
    removed_folder = tmp_path / "Removed"
    added_folder.mkdir()
    removed_folder.mkdir()
    (added_folder / "theme.mp3").write_bytes(b"theme")

    added = MediaItem(
        id=1,
        media_type=MediaType.MOVIE,
        title="Added",
        folder_path=str(added_folder),
    )
    removed = MediaItem(
        id=2,
        media_type=MediaType.MOVIE,
        title="Removed",
        folder_path=str(removed_folder),
    )
    seed_theme(removed, file_hash="stale-hash")
    db_session.add_all([added, removed])
    await db_session.commit()

    await make_local_assets(app_config=app_config, database=database).reconcile(
        kinds={ServerAsset.THEME}, source="renamer.scan"
    )

    await db_session.refresh(added)
    await db_session.refresh(removed)
    assert theme_file_hash(added) is not None
    assert theme_file_hash(removed) is None


async def test_reconcile_local_theme_files_recovers_id3_provenance(
    db_session: AsyncSession,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    app_config: Settings,
    database: Database,
) -> None:
    show_folder = tmp_path / "Show"
    show_folder.mkdir()
    (show_folder / "theme.mp3").write_bytes(b"audio-data")

    item = MediaItem(
        id=10,
        media_type=MediaType.SHOW,
        title="Show",
        folder_path=str(show_folder),
    )
    seed_theme(item, file_hash="stale-hash")
    db_session.add(item)
    await db_session.commit()

    async def fake_probe(_path: Path) -> ThemeAudioMetadata:
        return ThemeAudioMetadata(
            duration=35.0,
            youtube_id="abcDEF123_4",
            youtube_id_source=ThemeIdSource.SOURCE_URL,
            title="Show Theme",
        )

    monkeypatch.setattr(
        "overture.services.local_assets.theme.ffprobe_theme_metadata",
        fake_probe,
    )

    await make_local_assets(app_config=app_config, database=database).reconcile(
        kinds={ServerAsset.THEME}, source="renamer.scan"
    )

    await db_session.refresh(item)
    assert theme_of(item).youtube_id == "abcDEF123_4"
    assert theme_of(item).youtube_id_source is ThemeIdSource.SOURCE_URL
    assert theme_of(item).youtube_title == "Show Theme"
    assert theme_of(item).youtube_duration == 35
    assert theme_file_hash(item) is not None


@pytest.mark.parametrize("youtube_id", [None, "abcDEF123_4"])
@pytest.mark.parametrize("probe_fails_first", [False, True])
async def test_refresh_recovers_complete_metadata_and_caches_unchanged_files(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    youtube_id: str | None,
    *,
    probe_fails_first: bool,
    app_config: Settings,
    database: Database,
) -> None:
    path = tmp_path / "theme.mp3"
    path.write_bytes(b"theme audio")
    async with database.write_session() as session:
        item = MediaItem(
            id=20,
            media_type=MediaType.MOVIE,
            title="Movie",
            folder_path=str(tmp_path),
        )
        seed_theme(item, youtube_id)
        session.add(item)
    storage = AssetStorage(app_config=app_config)
    probe = AsyncMock(
        return_value=ThemeAudioMetadata(
            duration=35,
            youtube_id="abcDEF123_4",
            youtube_id_source=ThemeIdSource.SOURCE_URL,
            title="Theme",
        )
    )
    monkeypatch.setattr(
        "overture.services.local_assets.theme.ffprobe_theme_metadata", probe
    )
    hash_file = AsyncMock(wraps=storage.file_hash_async)
    monkeypatch.setattr(storage, "file_hash_async", hash_file)

    if probe_fails_first:
        probe.side_effect = [None, probe.return_value]
        assert await _refresh(20, storage, database)
    assert await _refresh(20, storage, database)
    assert not await _refresh(20, storage, database)
    assert hash_file.await_count == (2 if probe_fails_first else 1)
    assert probe.await_count == (2 if probe_fails_first else 1)
    async with database.read_session() as session:
        item = await session.get(MediaItem, 20)
        assert item is not None
        assert theme_of(item).youtube_id == "abcDEF123_4"
        assert theme_of(item).youtube_id_source is (
            ThemeIdSource.DOWNLOAD if youtube_id else ThemeIdSource.SOURCE_URL
        )
        assert theme_of(item).youtube_title == "Theme"
        assert theme_of(item).youtube_duration == 35
        assert theme_file_hash(item) == compute_file_hash(path)

    path.unlink()
    assert await _refresh(20, storage, database)
    async with database.read_session() as session:
        item = await session.get(MediaItem, 20)
        assert item is not None
        assert theme_file(item) is None


async def test_cleared_provenance_survives_reconciliation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    app_config: Settings,
    database: Database,
) -> None:
    (tmp_path / "theme.mp3").write_bytes(b"tagged audio")
    async with database.write_session() as session:
        item = MediaItem(
            id=30, media_type=MediaType.MOVIE, title="Movie", folder_path=str(tmp_path)
        )
        seed_theme(item, "dQw4w9WgXcQ")
        clear_selection(item, ServerAsset.THEME)
        session.add(item)
    probe = AsyncMock(
        return_value=ThemeAudioMetadata(
            duration=35,
            youtube_id="abcDEF123_4",
            title="Theme",
        )
    )
    monkeypatch.setattr(
        "overture.services.local_assets.theme.ffprobe_theme_metadata", probe
    )
    assert await _refresh(30, AssetStorage(app_config=app_config), database)
    probe.assert_awaited_once()
    async with database.read_session() as session:
        item = await session.get(MediaItem, 30)
        assert item is not None
        assert theme_of(item).youtube_id is None
        assert theme_of(item).youtube_title is None
        assert theme_of(item).youtube_duration is None
        assert theme_file_hash(item) is not None
        # The file's own length is recorded either way.
        facts = theme_file(item)
        assert facts is not None
        assert facts.duration == 35


@pytest.mark.parametrize("concurrent_clear", [False, True])
async def test_file_inspection_releases_writer_lock_and_preserves_concurrent_changes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    concurrent_clear: bool,
    app_config: Settings,
    database: Database,
) -> None:
    (tmp_path / "theme.mp3").write_bytes(b"tagged audio")
    async with database.write_session() as session:
        session.add(
            MediaItem(
                id=40,
                media_type=MediaType.MOVIE,
                title="Movie",
                folder_path=str(tmp_path),
            )
        )

    storage = AssetStorage(app_config=app_config)
    original_hash = storage.file_hash_async

    async def hash_file(path: Path) -> str | None:
        assert not database.write_lock.locked()
        return await original_hash(path)

    async def probe(_path: Path) -> ThemeAudioMetadata:
        assert not database.write_lock.locked()
        async with asyncio.timeout(1), database.write_session() as session:
            item = await session.get(MediaItem, 40)
            assert item is not None
            if concurrent_clear:
                clear_selection(item, ServerAsset.THEME)
            else:
                seed_theme(item, "dQw4w9WgXcQ", file_hash="new-download")
        return ThemeAudioMetadata(duration=35, youtube_id="abcDEF123_4", title="Old")

    monkeypatch.setattr(storage, "file_hash_async", hash_file)
    monkeypatch.setattr(
        "overture.services.local_assets.theme.ffprobe_theme_metadata", probe
    )
    assert not await _refresh(40, storage, database)
    async with database.read_session() as session:
        item = await session.get(MediaItem, 40)
        assert item is not None
        assert theme_of(item).youtube_id == (
            None if concurrent_clear else "dQw4w9WgXcQ"
        )
        assert theme_of(item).provenance_cleared == concurrent_clear
        assert theme_file_hash(item) == (None if concurrent_clear else "new-download")


@pytest.mark.parametrize("change", ["unreadable", "gone", "rewritten"])
async def test_a_theme_file_changing_as_it_is_read_is_left_for_the_next_refresh(
    db_session: AsyncSession,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    change: str,
    *,
    app_config: Settings,
    database: Database,
) -> None:
    theme = tmp_path / "theme.mp3"
    theme.write_bytes(b"theme")
    db_session.add(
        MediaItem(
            id=1, media_type=MediaType.MOVIE, title="M", folder_path=str(tmp_path)
        )
    )
    await db_session.commit()

    async def read(path: Path) -> str | None:
        if change == "gone":
            await asyncio.to_thread(path.unlink)
        elif change == "rewritten":
            await asyncio.to_thread(path.write_bytes, b"another theme")
        return None if change == "unreadable" else "hash"

    storage = AssetStorage(app_config=app_config)
    monkeypatch.setattr(storage, "file_hash_async", read)
    monkeypatch.setattr(
        "overture.services.local_assets.theme.ffprobe_theme_metadata",
        AsyncMock(return_value=None),
    )

    assert not await _refresh(1, storage, database)

    async with database.read_session() as session:
        assert theme_file_hash(await session.get_one(MediaItem, 1)) is None
