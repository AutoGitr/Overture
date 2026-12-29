"""Artwork uploaded from a browser: kept, selected, written and retained."""

lazy from datetime import timedelta
lazy from io import BytesIO
lazy from pathlib import Path

lazy import pytest
lazy from PIL import Image

lazy from overture.config import Settings
lazy from overture.db.ledger import find_asset
lazy from overture.db.models.asset import Asset
lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.session import Database
lazy from overture.domain import (
    ArtSource,
    ArtType,
    AssetStatus,
    MediaType,
    ServerAsset,
)
lazy from overture.integrations.tmdb import TMDBClient
lazy from overture.schemas.art import SaveArtRequest
lazy from overture.schemas.removal import AssetRemoval
lazy from overture.services import retention
lazy from overture.services.art.candidates import ArtCandidates
lazy from overture.services.art.matcher import ArtMatcher
lazy from overture.services.art.service import ArtService
lazy from overture.services.downloads.queue import DownloadQueue, JobTarget
lazy from overture.services.downloads.youtube import YouTubeResolver
lazy from overture.services.image_workers import ImageWorkers
lazy from overture.services.items.reads import ItemFacts, media_item_read_from_model
lazy from overture.services.removal import AssetRemover
lazy from overture.services.retention import prune_image_cache
lazy from overture.services.servers.images import RemoteImages
lazy from overture.services.storage.assets import AssetStorage
lazy from overture.services.storage.image_cache import ImageCache
lazy from overture.utils.errors import ConflictError, UnsupportedMediaError
lazy from tests.helpers.factories import file_hash_of
lazy from tests.helpers.mediux import no_mediux
lazy from tests.helpers.publishers import NullEventPublisher
lazy from tests.helpers.runtime_helpers import (
    Downloads,
    NoopProviderRegistry,
    art_service,
    cached,
    make_downloads,
    unused,
)


def _poster(color: str = "red") -> bytes:
    buffer = BytesIO()
    Image.new("RGB", (200, 300), color=color).save(buffer, format="PNG")
    return buffer.getvalue()


def _downloads(
    cache: ImageCache, *, app_config: Settings, database: Database
) -> Downloads:
    return make_downloads(
        NullEventPublisher(),
        provider_registry=NoopProviderRegistry(),
        asset_storage=AssetStorage(app_config=app_config),
        images=unused(RemoteImages),
        youtube_resolver=unused(YouTubeResolver),
        image_cache=cache,
        app_config=app_config,
        database=database,
    )


def _service(
    cache: ImageCache,
    *,
    app_config: Settings,
    database: Database,
    downloads: DownloadQueue | None = None,
) -> ArtService:
    registry = NoopProviderRegistry()
    return art_service(
        app_config=app_config,
        database=database,
        asset_storage=AssetStorage(app_config=app_config),
        matcher=unused(ArtMatcher),
        downloads=downloads
        or _downloads(cache, app_config=app_config, database=database).queue,
        publisher=NullEventPublisher(),
        candidates=ArtCandidates(
            database=database,
            provider_registry=registry,
            tmdb_client=unused(TMDBClient),
            mediux=no_mediux(),
            app_config=app_config,
        ),
        images=unused(RemoteImages),
        image_cache=cache,
        remover=AssetRemover(
            asset_storage=AssetStorage(app_config=app_config),
            provider_registry=registry,
            database=database,
        ),
    )


async def _item(database: Database, folder: Path | None) -> int:
    async with database.write_session() as session:
        item = MediaItem(
            media_type=MediaType.MOVIE,
            title="Alien",
            folder_path=str(folder) if folder else None,
        )
        session.add(item)
        await session.flush()
        assert item.id is not None
        return item.id


async def _slot(database: Database, item_id: int) -> Asset | None:
    async with database.read_session() as session:
        item = await session.get(MediaItem, item_id)
        assert item is not None
        return find_asset(item, ServerAsset.POSTER)


async def test_an_upload_must_be_a_jpeg_or_png(
    tmp_path: Path, *, app_config: Settings, database: Database
) -> None:
    service = _service(
        ImageCache(tmp_path / "images", tmp_path / "uploads", workers=ImageWorkers(1)),
        app_config=app_config,
        database=database,
    )

    with pytest.raises(UnsupportedMediaError):
        await service.upload(b"GIF89a not an image")
    kept = await service.upload(_poster())

    assert (kept.width, kept.height) == (200, 300)
    cache = ImageCache(
        tmp_path / "images", tmp_path / "uploads", workers=ImageWorkers(1)
    )
    assert await cache.original(kept.upload_hash)
    assert await cache.existing_thumb(kept.upload_hash)


async def test_an_upload_is_selected_then_written_beside_the_media(
    tmp_path: Path, *, app_config: Settings, database: Database
) -> None:
    folder = tmp_path / "Alien (1979)"
    folder.mkdir()
    cache = ImageCache(
        tmp_path / "images", tmp_path / "uploads", workers=ImageWorkers(1)
    )
    downloads = _downloads(cache, app_config=app_config, database=database)
    service = _service(
        cache, app_config=app_config, database=database, downloads=downloads.queue
    )
    item_id = await _item(database, folder)
    upload = await service.upload(_poster())

    response = await service.save(
        item_id, ArtType.POSTER, SaveArtRequest(upload_hash=upload.upload_hash)
    )

    slot = await _slot(database, item_id)
    assert slot is not None
    assert (slot.url, slot.upload_hash, file_hash_of(slot)) == (
        None,
        upload.upload_hash,
        None,
    )
    [download] = downloads.queue.active
    assert download.target == JobTarget(
        ServerAsset.POSTER, upload.upload_hash, media_item_id=item_id, uploaded=True
    )
    assert response.selection.job_id == download.id

    await downloads.runner.run(download)

    slot = await _slot(database, item_id)
    assert slot is not None
    assert file_hash_of(slot) == upload.upload_hash
    assert (folder / "poster.png").read_bytes() == _poster()
    async with database.read_session() as session:
        item = await session.get(MediaItem, item_id)
        assert item is not None
        read = media_item_read_from_model(item, ItemFacts(assets=item, seasons=[]))
    assert (
        read.assets.poster.status,
        read.assets.poster.source,
    ) == (
        AssetStatus.COMPLETE,
        ArtSource.UPLOAD,
    )


async def test_an_item_without_a_folder_keeps_its_upload_as_its_file(
    tmp_path: Path, *, app_config: Settings, database: Database
) -> None:
    service = _service(
        ImageCache(tmp_path / "images", tmp_path / "uploads", workers=ImageWorkers(1)),
        app_config=app_config,
        database=database,
    )
    item_id = await _item(database, None)
    upload = await service.upload(_poster())

    response = await service.save(
        item_id, ArtType.POSTER, SaveArtRequest(upload_hash=upload.upload_hash)
    )

    assert response.selection.job_id is None
    assert response.item.assets.poster.content_hash == upload.upload_hash
    assert response.item.assets.poster.status is AssetStatus.COMPLETE
    await service.remove(item_id, ArtType.POSTER, AssetRemoval())
    removed = await _slot(database, item_id)
    assert removed is not None
    assert removed.status is AssetStatus.MISSING


async def test_an_upload_the_cache_no_longer_keeps_is_refused(
    tmp_path: Path, *, app_config: Settings, database: Database
) -> None:
    service = _service(
        ImageCache(tmp_path / "images", tmp_path / "uploads", workers=ImageWorkers(1)),
        app_config=app_config,
        database=database,
    )
    item_id = await _item(database, None)

    with pytest.raises(ConflictError):
        await service.save(
            item_id, ArtType.POSTER, SaveArtRequest(upload_hash="d" * 64)
        )


async def test_retention_never_deletes_an_upload(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    app_config: Settings,
    database: Database,
) -> None:
    # Every cached file is old enough to go unless something names it.
    monkeypatch.setattr(retention, "UNUSED_IMAGE_RETENTION", timedelta(days=-1))
    cache = ImageCache(
        tmp_path / "cache", tmp_path / "uploads", workers=ImageWorkers(1)
    )
    service = _service(cache, app_config=app_config, database=database)
    unselected = await service.upload(_poster("red"))
    stray = await cached(cache, _poster("green"))
    interrupted = tmp_path / "uploads" / ".staging" / ".write.tmp"
    interrupted.parent.mkdir(parents=True, exist_ok=True)
    interrupted.write_bytes(b"half")

    await prune_image_cache(database=database, image_cache=cache)

    assert await cache.original(unselected.upload_hash)
    assert not await cache.original(stray.file_hash)
    assert not interrupted.exists()


async def test_storing_an_upload_again_repairs_a_damaged_copy(tmp_path: Path) -> None:
    cache = ImageCache(
        tmp_path / "cache", tmp_path / "uploads", workers=ImageWorkers(1)
    )
    kept = (await cache.keep(_poster("red"), upload=True)).facts.content_hash
    stored = await cache.original(kept)
    assert stored is not None
    stored.path.write_bytes(b"")

    await cache.keep(_poster("red"), upload=True)

    assert (await cache.read(kept)).data == _poster("red")
