"""Keeping, finding and pruning the images the cache holds."""

lazy import os
lazy from pathlib import Path

lazy import pytest

lazy from overture.services.image_workers import ImageWorkers
lazy from overture.services.storage.image_cache import CachedOriginal, ImageCache
lazy from tests.helpers.factories import png_header
lazy from tests.helpers.runtime_helpers import unused


async def test_images_are_named_by_the_hash_of_their_bytes(tmp_path: Path) -> None:
    cache = ImageCache(
        tmp_path / "cache", tmp_path / "uploads", workers=unused(ImageWorkers)
    )

    assert await cache.original("../escape") is None
    assert await cache.existing_thumb("../escape") is None
    with pytest.raises(ValueError, match="hash of its bytes"):
        await cache.thumb(CachedOriginal("../escape", tmp_path / "a.jpg"))
    with pytest.raises(FileNotFoundError):
        await cache.import_original(tmp_path / "missing.jpg", tmp_path)


async def test_pruning_spares_what_is_new_and_passes_over_what_has_gone(
    tmp_path: Path,
) -> None:
    cache = ImageCache(
        tmp_path / "cache", tmp_path / "uploads", workers=unused(ImageWorkers)
    )
    kept = (await cache.store_original(png_header(2, 3))).path
    staging = kept.parents[2] / "staging"
    old, new = (staging / f".overture-{name}.tmp" for name in ("old", "new"))
    for path in (old, new):
        path.write_bytes(b"interrupted")
    os.utime(old, (1, 1))
    # An image another pass deletes first is missing once it is looked at.
    (kept.parent / "gone.jpg").symlink_to(tmp_path / "gone")

    assert await cache.prune(set(), older_than=2) == 1

    assert kept.exists()
    assert (old.exists(), new.exists()) == (False, True)
