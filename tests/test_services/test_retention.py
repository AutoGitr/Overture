"""Retention deletes what nothing reads any more, and nothing else."""

lazy import os
lazy from datetime import UTC, datetime, timedelta
lazy from pathlib import Path

lazy import pytest
lazy from sqlmodel import select, text
lazy from sqlmodel.ext.asyncio.session import AsyncSession

lazy from overture.db.ledger import select_art
lazy from overture.db.models.job_result import JobRun
lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.models.season import Season
lazy from overture.db.models.term import Term
lazy from overture.db.session import Database
lazy from overture.domain import ArtType, JobKind, MediaType, ServerAsset, TermKind
lazy from overture.services import retention
lazy from overture.services.image_workers import ImageWorkers
lazy from overture.services.storage.image_cache import ImageCache
lazy from overture.utils.art_urls import PublicArtUrl
lazy from tests.helpers.factories import jpeg, seed_asset
lazy from tests.helpers.runtime_helpers import cached

NOW = datetime(2026, 8, 1, tzinfo=UTC)


@pytest.fixture(autouse=True)
def frozen_now(monkeypatch: pytest.MonkeyPatch) -> None:
    """Freeze the clock retention prunes against."""

    def fixed_now() -> datetime:
        return NOW

    monkeypatch.setattr(retention, "utc_now", fixed_now)


_TABLE_COUNT_QUERIES = frozendict(
    {
        "media_items": text("select count(*) from media_items"),
        "seasons": text("select count(*) from seasons"),
        "assets": text("select count(*) from assets"),
    }
)


async def _count(session: AsyncSession, table: str) -> int:
    conn = await session.connection()
    result = await conn.execute(_TABLE_COUNT_QUERIES[table])
    return result.scalar() or 0


async def test_long_removed_items_are_deleted_with_everything_they_own(
    db_session: AsyncSession,
) -> None:
    stale = NOW - retention.REMOVED_ITEM_RETENTION - timedelta(days=1)
    removed = MediaItem(
        id=1, media_type=MediaType.SHOW, title="Gone", server_removed_at=stale
    )
    recently_removed = MediaItem(
        id=2,
        media_type=MediaType.SHOW,
        title="Recently Gone",
        server_removed_at=NOW - timedelta(days=1),
    )
    present = MediaItem(id=3, media_type=MediaType.MOVIE, title="Here")
    db_session.add_all([removed, recently_removed, present])
    await db_session.commit()

    season = Season(id=10, media_item_id=1, season_num=1, episode_count=1)
    db_session.add(season)
    await db_session.commit()
    select_art(removed, ServerAsset.POSTER, PublicArtUrl("https://img.test/p.jpg"))
    select_art(
        season, ServerAsset.SEASON_POSTER, PublicArtUrl("https://img.test/s.jpg")
    )
    db_session.add_all([removed, season])
    await db_session.commit()

    result = await retention.prune(db_session)
    await db_session.commit()

    assert result.media_items == 1
    assert await _count(db_session, "media_items") == 2
    assert await _count(db_session, "seasons") == 0
    assert await _count(db_session, "assets") == 0


async def test_only_results_past_their_time_are_deleted(
    db_session: AsyncSession,
) -> None:
    edge = NOW - retention.FINISHED_JOB_RETENTION
    finished = {
        "old": edge - timedelta(seconds=1),
        "kept": edge,
        "recent": NOW,
        "running": None,
    }
    db_session.add_all(
        JobRun(id=name, kind=JobKind.SYNC, started_at=edge, finished_at=ended)
        for name, ended in finished.items()
    )
    term = Term(kind=TermKind.GENRE, name="Unused")
    db_session.add(term)
    await db_session.commit()

    result = await retention.prune(db_session)

    left = (await db_session.exec(select(JobRun.id))).all()
    assert set(left) == {"kept", "recent", "running"}
    assert (result.media_items, result.terms) == (0, 1)


async def test_a_quiet_pass_reports_nothing_deleted(db_session: AsyncSession) -> None:
    result = await retention.prune(db_session)

    assert result.total == 0


async def test_retention_pass_prunes_unreferenced_cached_images_after_grace_window(
    tmp_path: Path,
    database: Database,
) -> None:
    image_cache = ImageCache(
        tmp_path / "cache", tmp_path / "uploads", workers=ImageWorkers(1)
    )
    referenced = await cached(image_cache, jpeg("red"))
    stale_unused = await cached(image_cache, jpeg("blue"))
    fresh_unused = await cached(image_cache, jpeg("green"))
    referenced_thumb = await image_cache.thumb(referenced)
    stale_thumb = await image_cache.thumb(stale_unused)

    stale_mtime = (
        NOW - retention.UNUSED_IMAGE_RETENTION - timedelta(hours=1)
    ).timestamp()
    for path in (
        referenced.path,
        referenced_thumb,
        stale_unused.path,
        stale_thumb,
    ):
        os.utime(path, (stale_mtime, stale_mtime))
    fresh_mtime = (NOW - timedelta(hours=1)).timestamp()
    os.utime(fresh_unused.path, (fresh_mtime, fresh_mtime))

    async with database.write_session() as session:
        movie = MediaItem(id=1, media_type=MediaType.MOVIE, title="Movie")
        session.add(movie)
        await session.flush()
        seed_asset(movie, ArtType.POSTER, file_hash=referenced.file_hash)
        session.add(movie)

    await retention.run_retention_pass(database=database, image_cache=image_cache)

    assert await image_cache.original(referenced.file_hash) == referenced
    assert referenced_thumb.is_file()
    assert await image_cache.original(fresh_unused.file_hash) == fresh_unused
    assert await image_cache.original(stale_unused.file_hash) is None
    assert not stale_thumb.exists()
    assert not stale_unused.path.parent.exists()
    assert not stale_thumb.parent.exists()


async def test_keeping_an_image_already_cached_spares_it_from_pruning(
    tmp_path: Path,
) -> None:
    image_cache = ImageCache(
        tmp_path / "cache", tmp_path / "uploads", workers=ImageWorkers(1)
    )
    folder = tmp_path / "Movie"
    folder.mkdir()
    (folder / "poster.jpg").write_bytes(jpeg("red"))
    stored = await cached(image_cache, jpeg("blue"))
    imported = await image_cache.import_original(folder / "poster.jpg", folder)
    long_ago = (datetime.now(UTC) - timedelta(days=365)).timestamp()
    for path in (stored.path, imported.path):
        os.utime(path, (long_ago, long_ago))

    # A download keeps the same images again, before its slot records them.
    await cached(image_cache, jpeg("blue"))
    await image_cache.import_original(folder / "poster.jpg", folder)
    yesterday = (datetime.now(UTC) - timedelta(days=1)).timestamp()
    assert await image_cache.prune(set(), older_than=yesterday) == 0

    assert stored.path.is_file()
    assert imported.path.is_file()


async def test_image_cache_usage_counts_originals_and_thumbnails(
    tmp_path: Path,
) -> None:
    image_cache = ImageCache(
        tmp_path / "cache", tmp_path / "uploads", workers=ImageWorkers(1)
    )
    assert (await image_cache.usage()).originals.files == 0
    red = await cached(image_cache, jpeg("red"))
    blue = await cached(image_cache, jpeg("blue"))
    thumbs = [await image_cache.thumb(kept) for kept in (red, blue)]

    usage = await image_cache.usage()

    assert usage.originals.files == 2
    assert usage.originals.size_bytes == sum(
        path.stat().st_size for path in (tmp_path / "cache" / "originals").rglob("*.*")
    )
    assert usage.thumbs.files == 2
    assert usage.thumbs.size_bytes == sum(path.stat().st_size for path in thumbs)


async def test_a_pass_that_removes_rows_says_how_many(
    tmp_path: Path, database: Database, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level("INFO")
    image_cache = ImageCache(
        tmp_path / "cache", tmp_path / "uploads", workers=ImageWorkers(1)
    )
    async with database.write_session() as session:
        session.add(
            MediaItem(
                id=1,
                media_type=MediaType.MOVIE,
                title="Gone",
                server_removed_at=NOW
                - retention.REMOVED_ITEM_RETENTION
                - timedelta(days=1),
            )
        )

    result = await retention.run_retention_pass(
        database=database, image_cache=image_cache
    )

    assert result.total == 1
    assert "1 removed media items and 0 unused metadata values" in caplog.text
    assert "cached image files" not in caplog.text
