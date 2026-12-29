"""Keeping, finding and pruning the images the cache holds."""

lazy import asyncio
lazy import os
lazy from collections.abc import Callable
lazy from pathlib import Path
lazy from typing import override

lazy import pytest

lazy from overture.services.image_workers import ImageWorkers
lazy from overture.services.storage.image_cache import CachedOriginal, ImageCache
lazy from tests.helpers.factories import jpeg, png_header
lazy from tests.helpers.runtime_helpers import cached, unused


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


async def test_requests_for_the_same_thumbnail_share_one_render(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rendered: list[Path] = []

    class Workers(ImageWorkers):
        @override
        async def render_thumb(self, path: Path, bounds: tuple[int, int]) -> bytes:
            del bounds
            rendered.append(path)
            await asyncio.sleep(0)
            return b"thumbnail"

        @override
        async def compute_from_file(self, path: Path) -> str:
            return "fingerprint"

    async def inline[T, **P](
        function: Callable[P, T], *args: P.args, **kwargs: P.kwargs
    ) -> T:
        return function(*args, **kwargs)

    cache = ImageCache(tmp_path / "cache", tmp_path / "uploads", workers=Workers(1))
    original = await cached(cache, png_header(2, 3))
    (await cache.thumb(original)).unlink()
    rendered.clear()
    # Without threads a request only yields while it renders or waits for the
    # lock, so the second always misses the thumbnail before the first keeps it.
    monkeypatch.setattr("overture.services.storage.image_cache.owned_thread", inline)

    first, second = await asyncio.gather(cache.thumb(original), cache.thumb(original))

    assert first == second
    assert first.read_bytes() == b"thumbnail"
    assert rendered == [original.path]


async def test_pruning_spares_what_is_new_and_passes_over_what_has_gone(
    tmp_path: Path,
) -> None:
    cache = ImageCache(
        tmp_path / "cache", tmp_path / "uploads", workers=ImageWorkers(1)
    )
    kept = (await cached(cache, jpeg())).path
    staging = kept.parents[2] / "staging"
    old, older, new = (
        staging / f".overture-{name}.tmp" for name in ("old", "older", "new")
    )
    for path in (old, older, new):
        path.write_bytes(b"interrupted")
    for path in (old, older):
        os.utime(path, (1, 1))
    # An image another pass deletes first is missing once it is looked at.
    (kept.parent / "gone.jpg").symlink_to(tmp_path / "gone")

    assert await cache.prune(set(), older_than=2) == 2

    assert kept.exists()
    assert [path.exists() for path in (old, older, new)] == [False, False, True]


async def test_pruning_counts_every_image_it_deletes_beside_those_kept(
    tmp_path: Path,
) -> None:
    cache = ImageCache(
        tmp_path / "cache", tmp_path / "uploads", workers=ImageWorkers(1)
    )
    kept = await cached(cache, jpeg())
    # Named as images of the same shard, on both sides of the one that is kept.
    unused = [kept.path.with_name(f"{name}.jpg") for name in ("0", "1", "y", "z")]
    for path in (kept.path, *unused):
        if path != kept.path:
            path.write_bytes(b"unused")
        os.utime(path, (1, 1))

    assert await cache.prune({kept.file_hash}, older_than=2) == len(unused)

    assert list(kept.path.parent.iterdir()) == [kept.path]
