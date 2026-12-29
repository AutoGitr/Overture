"""What reading one local artwork file records, and what it leaves alone."""

lazy import asyncio
lazy import os
lazy from collections.abc import Awaitable, Callable
lazy from dataclasses import dataclass, replace
lazy from functools import partial
lazy from pathlib import Path
lazy from unittest.mock import AsyncMock

lazy import pytest
lazy from PIL import Image

lazy from overture.config import Settings
lazy from overture.db.ledger import FileFacts, local_file, read_asset, record_file
lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.models.season import Season
lazy from overture.db.session import Database
lazy from overture.domain import ArtType, MediaType, ServerAsset
lazy from overture.services.image_workers import ImageWorkers
lazy from overture.services.local_assets.art import UNREADABLE, LocalArtInspector
lazy from overture.services.storage.assets import AssetStorage, FolderListing
lazy from overture.services.storage.image_cache import ImageCache
lazy from tests.helpers.runtime_helpers import make_image_cache

FINGERPRINT = "0" * 16


@dataclass(slots=True)
class Inspector:
    """A real inspector, with the parts a test makes fail."""

    art: LocalArtInspector
    storage: AssetStorage
    workers: ImageWorkers
    cache: ImageCache


@pytest.fixture
def inspector(app_config: Settings, monkeypatch: pytest.MonkeyPatch) -> Inspector:
    storage = AssetStorage(app_config=app_config)
    workers = ImageWorkers(app_config.IMAGE_WORKERS)
    cache = make_image_cache(app_config)
    monkeypatch.setattr(
        workers, "compute_from_file", AsyncMock(return_value=FINGERPRINT)
    )
    return Inspector(
        LocalArtInspector(storage, workers, cache), storage, workers, cache
    )


@pytest.fixture
def poster(tmp_path: Path) -> Path:
    folder = tmp_path / "Show"
    folder.mkdir()
    path = folder / "poster.jpg"
    Image.new("RGB", (10, 15)).save(path)
    return path


def _while_fingerprinting(
    inspector: Inspector,
    monkeypatch: pytest.MonkeyPatch,
    change: Callable[[], Awaitable[object]],
) -> None:
    """Make *change* happen between reading a file and recording it."""

    async def compute(_path: str) -> str:
        await change()
        return FINGERPRINT

    monkeypatch.setattr(inspector.workers, "compute_from_file", compute)


async def test_a_file_that_is_gone_or_cannot_be_read_is_unreadable(
    inspector: Inspector, poster: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    missing = poster.with_name("gone.jpg")
    assert await inspector.art.inspect(missing, poster.parent, None) is UNREADABLE

    text = poster.with_name("background.jpg")
    await asyncio.to_thread(text.write_text, "not an image")
    with monkeypatch.context() as patched:
        patched.setattr(
            inspector.storage, "file_hash_async", AsyncMock(return_value=None)
        )
        assert await inspector.art.inspect(text, poster.parent, None) is UNREADABLE
    with monkeypatch.context() as patched:
        patched.setattr(
            inspector.cache,
            "import_original",
            AsyncMock(side_effect=OSError("read error")),
        )
        assert await inspector.art.inspect(poster, poster.parent, None) is UNREADABLE


async def test_a_file_that_changes_while_it_is_read_is_unreadable(
    inspector: Inspector, poster: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def rewrite() -> None:
        await asyncio.to_thread(poster.write_bytes, b"new")

    async def remove() -> None:
        await asyncio.to_thread(poster.unlink)

    _while_fingerprinting(inspector, monkeypatch, rewrite)
    assert await inspector.art.inspect(poster, poster.parent, None) is UNREADABLE

    await asyncio.to_thread(Image.new("RGB", (10, 15)).save, poster)
    _while_fingerprinting(inspector, monkeypatch, remove)
    assert await inspector.art.inspect(poster, poster.parent, None) is UNREADABLE


async def test_an_unchanged_file_is_not_read_again(
    inspector: Inspector, poster: Path
) -> None:
    known = await inspector.art.inspect(poster, poster.parent, None)
    assert isinstance(known, FileFacts)
    assert await inspector.art.inspect(poster, poster.parent, known) is known


async def test_a_touched_file_of_the_same_bytes_keeps_its_fingerprint(
    inspector: Inspector, poster: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    known = await inspector.art.inspect(poster, poster.parent, None)
    assert isinstance(known, FileFacts)
    await asyncio.to_thread(os.utime, poster, ns=(1, 1))
    compute = AsyncMock()
    monkeypatch.setattr(inspector.workers, "compute_from_file", compute)

    again = await inspector.art.inspect(poster, poster.parent, known)

    assert again == replace(known, file_mtime_ns=1)
    compute.assert_not_awaited()


async def test_a_file_gone_between_its_listing_and_its_read_keeps_its_record(
    inspector: Inspector,
    poster: Path,
    monkeypatch: pytest.MonkeyPatch,
    database: Database,
) -> None:
    item = MediaItem(
        id=1, media_type=MediaType.SHOW, title="Show", folder_path=str(poster.parent)
    )
    record_file(item, ServerAsset.POSTER, FileFacts("hash", 1, 1, FINGERPRINT))

    def listed(*_args: object, **_options: object) -> Path:
        return poster.with_name("gone.jpg")

    monkeypatch.setattr(inspector.storage, "find_local_art_path", listed)

    assert not await inspector.art.refresh_item(
        item, [], database, art_types=[ArtType.POSTER], listing=FolderListing()
    )


async def _show(database: Database, folder: Path, season: Path | None) -> None:
    async with database.write_session() as session:
        session.add(
            MediaItem(
                id=1, media_type=MediaType.SHOW, title="Show", folder_path=str(folder)
            )
        )
        session.add(
            Season(
                id=5,
                media_item_id=1,
                season_num=1,
                folder_path=str(season) if season else None,
            )
        )


async def _refresh_season(inspector: Inspector, database: Database) -> bool:
    async with database.read_session() as session:
        item = await session.get_one(MediaItem, 1)
        season = await session.get_one(Season, 5)
    return await inspector.art.refresh_item(
        item,
        [season],
        database,
        art_types=[ArtType.SEASON_POSTER],
        listing=FolderListing(),
    )


@pytest.fixture
def season_folder(poster: Path) -> Path:
    folder = poster.parent / "Season 01"
    folder.mkdir()
    Image.new("RGB", (10, 15)).save(folder / "Season01.jpg")
    return folder


async def _move_show(database: Database) -> None:
    async with database.write_session() as session:
        (await session.get_one(MediaItem, 1)).folder_path = "/moved"


async def _move_season(database: Database) -> None:
    async with database.write_session() as session:
        (await session.get_one(Season, 5)).folder_path = "/moved"


async def _delete_season(database: Database) -> None:
    async with database.write_session() as session:
        await session.delete(await session.get_one(Season, 5))


@pytest.mark.parametrize("change", [_move_show, _move_season, _delete_season])
async def test_what_a_sync_moved_meanwhile_is_left_to_the_next_refresh(
    inspector: Inspector,
    season_folder: Path,
    monkeypatch: pytest.MonkeyPatch,
    database: Database,
    change: Callable[[Database], Awaitable[None]],
) -> None:
    """The season's folder was found, but its row is no longer the one inspected."""
    await _show(database, season_folder.parent, None)
    _while_fingerprinting(inspector, monkeypatch, partial(change, database))

    assert not await _refresh_season(inspector, database)


async def test_a_poster_recorded_meanwhile_is_not_overwritten(
    inspector: Inspector,
    season_folder: Path,
    monkeypatch: pytest.MonkeyPatch,
    database: Database,
) -> None:
    await _show(database, season_folder.parent, season_folder)
    downloaded = FileFacts("downloaded", 1, 1, FINGERPRINT)

    async def download() -> None:
        async with database.write_session() as session:
            season = await session.get_one(Season, 5)
            record_file(season, ServerAsset.SEASON_POSTER, downloaded)

    _while_fingerprinting(inspector, monkeypatch, download)

    assert not await _refresh_season(inspector, database)
    async with database.read_session() as session:
        season = await session.get_one(Season, 5)
    assert local_file(read_asset(season, ServerAsset.SEASON_POSTER)) == downloaded
