"""Monitoring and removing titles commits and publishes the whole set at once."""

lazy import asyncio
lazy from pathlib import Path

lazy import pytest
lazy from sqlmodel import select

lazy from overture.config import Settings
lazy from overture.db.ledger import read_asset, select_art
lazy from overture.db.models.asset import Asset
lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.models.season import Season
lazy from overture.db.session import Database
lazy from overture.domain import ArtType, MediaType, ServerAsset
lazy from overture.schemas.library import ItemIds, ItemsMonitored
lazy from overture.services.downloads.queue import JobTarget
lazy from overture.utils.art_urls import PublicArtUrl
lazy from tests.helpers.factories import (
    seed_asset,
    seed_theme,
    theme_file_hash,
    theme_of,
)
lazy from tests.helpers.runtime_helpers import (
    RecordingPublisher,
    make_runtime,
    queued_targets,
)


@pytest.mark.parametrize("monitored", [True, False, None])
async def test_a_change_leaves_the_other_titles_alone(
    tmp_path: Path, database: Database, app_config: Settings, monitored: bool | None
) -> None:
    """Whether the titles become monitored; ``None`` removes them."""
    events = RecordingPublisher()
    runtime = make_runtime(
        config_dir=tmp_path, database=database, app_config=app_config, events=events
    )
    async with database.write_session() as session:
        for item_id in (1, 2, 3):
            item = seed_theme(
                MediaItem(
                    id=item_id,
                    title=f"Show {item_id}",
                    media_type=MediaType.SHOW,
                    monitored=not monitored,
                ),
                "saved-theme",
                title="Theme",
                duration=60,
                file_hash="local-hash",
            )
            select_art(item, ServerAsset.POSTER, PublicArtUrl("poster"))
            seed_asset(item, ArtType.POSTER, file_hash="poster-hash")
            season = Season(id=item_id, media_item_id=item_id, season_num=1)
            select_art(season, ServerAsset.SEASON_POSTER, PublicArtUrl("season"))
            session.add(item)
            await session.flush()
            session.add(season)

    asked = [1, 2, 999]
    if monitored is None:
        event = "library.items.removed"
        result = await runtime.library.remove_items(ItemIds(item_ids=asked))
    else:
        event = "library.items.monitored"
        result = await runtime.library.set_monitored(
            ItemsMonitored(item_ids=asked, monitored=monitored)
        )
    assert set(result.item_ids) == {1, 2}
    assert events.events == [(event, result.model_dump(mode="json"))]

    async with database.read_session() as session:
        items = {
            item.id: item for item in (await session.exec(select(MediaItem))).all()
        }
        seasons = (await session.exec(select(Season))).all()
        slots = (await session.exec(select(Asset))).unique().all()
        assert theme_of(items[3]).youtube_id == "saved-theme"
        assert read_asset(items[3], ServerAsset.POSTER).url == "poster"
        assert items[3].monitored is not monitored
        if monitored is None:
            assert set(items) == {3}
            assert [season.media_item_id for season in seasons] == [3]
            assert len(slots) == 3
        else:
            for item_id in (1, 2):
                item = items[item_id]
                assert theme_file_hash(item) == "local-hash"
                assert item.monitored is monitored


async def test_deleting_titles_drops_their_downloads_alone(
    tmp_path: Path, database: Database, app_config: Settings
) -> None:
    runtime = make_runtime(
        config_dir=tmp_path, database=database, app_config=app_config
    )
    poster = "https://image.tmdb.org/t/p/original/a.jpg"
    kept = JobTarget(ServerAsset.POSTER, poster, media_item_id=2)
    async with database.write_session() as session:
        session.add_all(
            MediaItem(id=number, media_type=MediaType.SHOW, title="Show")
            for number in (1, 2)
        )
        await session.flush()
        session.add(Season(id=5, media_item_id=1, season_num=1))
        for target in (
            JobTarget(ServerAsset.POSTER, poster, media_item_id=1),
            JobTarget(ServerAsset.THEME, "abcDEF123_4", media_item_id=1),
            JobTarget(ServerAsset.SEASON_POSTER, poster, media_item_id=1, season_id=5),
            kept,
        ):
            runtime.downloads.queue_job(session, target, "Show")

    await runtime.library.remove_items(ItemIds(item_ids=[1]))

    assert queued_targets(runtime.downloads) == [kept]


async def test_a_change_of_titles_already_gone_changes_nothing(
    tmp_path: Path, database: Database, app_config: Settings
) -> None:
    events = RecordingPublisher()
    runtime = make_runtime(
        config_dir=tmp_path, database=database, app_config=app_config, events=events
    )
    gone = [998, 999]
    monitored = await runtime.library.set_monitored(
        ItemsMonitored(item_ids=gone, monitored=True)
    )
    removed = await runtime.library.remove_items(ItemIds(item_ids=gone))
    assert monitored.item_ids == removed.item_ids == []
    assert events.events == []


async def test_a_change_may_name_more_titles_than_sqlite_takes_parameters(
    tmp_path: Path, database: Database, app_config: Settings
) -> None:
    events = RecordingPublisher()
    runtime = make_runtime(
        config_dir=tmp_path, database=database, app_config=app_config, events=events
    )
    async with database.write_session() as session:
        session.add_all(
            MediaItem(id=item_id, title="Movie", media_type=MediaType.MOVIE)
            for item_id in (1, 40_000)
        )

    result = await runtime.library.set_monitored(
        ItemsMonitored(item_ids=list(range(1, 40_001)), monitored=False)
    )

    assert sorted(result.item_ids) == [1, 40_000]
    assert len(events.events) == 1
    async with database.read_session() as session:
        items = (await session.exec(select(MediaItem))).all()
        assert [item.monitored for item in items] == [False, False]


async def test_removal_waits_for_a_download_saving_to_an_item(
    tmp_path: Path, database: Database, app_config: Settings
) -> None:
    runtime = make_runtime(
        config_dir=tmp_path, database=database, app_config=app_config
    )
    async with database.write_session() as session:
        for item_id in (1, 2):
            session.add(
                MediaItem(id=item_id, title="Movie", media_type=MediaType.MOVIE)
            )
    saving = asyncio.Event()
    saved = asyncio.Event()

    async def save() -> None:
        # A download holds the item's lock while it writes and records a file.
        async with runtime.asset_storage.asset_locks.acquire(2):
            saving.set()
            await saved.wait()

    download = asyncio.create_task(save())
    await saving.wait()
    delete = asyncio.create_task(runtime.library.remove_items(ItemIds(item_ids=[1, 2])))
    for _ in range(20):
        await asyncio.sleep(0)
    async with database.read_session() as session:
        assert await session.get(MediaItem, 2) is not None
    assert not delete.done()

    saved.set()
    await download
    result = await delete

    assert sorted(result.item_ids) == [1, 2]
