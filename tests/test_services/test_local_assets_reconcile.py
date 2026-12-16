"""Coverage for refreshing local file records across a scope of items."""

lazy import os
lazy from pathlib import Path
lazy from typing import Any

lazy import pytest
lazy from PIL import Image
lazy from sqlmodel.ext.asyncio.session import AsyncSession

lazy from overture.config import Settings
lazy from overture.db.ledger import read_asset
lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.models.season import Season
lazy from overture.db.session import Database
lazy from overture.domain import MediaType, ServerAsset
lazy from tests.helpers.asset_run_helpers import (
    fast_fingerprints,
)
lazy from tests.helpers.factories import file_hash_of
lazy from tests.helpers.runtime_helpers import make_local_assets


async def test_reconcile_records_item_and_season_art_only_inside_the_roots(
    db_session: AsyncSession,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    app_config: Settings,
    database: Database,
) -> None:
    movie = tmp_path / "movies" / "Movie"
    show = tmp_path / "tv" / "Show"
    outside = tmp_path / "other" / "Outside"
    for folder in (movie, show / "Season 01", outside):
        folder.mkdir(parents=True)
    for poster in (
        movie / "poster.jpg",
        show / "Season 01" / "Season01.jpg",
        outside / "poster.jpg",
    ):
        Image.new("RGB", (100, 150)).save(poster)
    db_session.add_all(
        [
            MediaItem(
                id=1, media_type=MediaType.MOVIE, title="Movie", folder_path=str(movie)
            ),
            MediaItem(
                id=2, media_type=MediaType.SHOW, title="Show", folder_path=str(show)
            ),
            MediaItem(
                id=3,
                media_type=MediaType.MOVIE,
                title="Outside",
                folder_path=str(outside),
            ),
            Season(id=20, media_item_id=2, season_num=1),
        ]
    )
    await db_session.commit()
    local_assets = make_local_assets(
        app_config=app_config,
        database=database,
        image_workers=fast_fingerprints(monkeypatch, app_config=app_config),
    )

    await local_assets.reconcile(
        roots_by_media_type={
            MediaType.MOVIE: [str(tmp_path / "movies")],
            MediaType.SHOW: [str(tmp_path / "tv")],
        },
        source="renamer.scan",
    )

    async with database.read_session() as session:
        recorded = {
            item_id: file_hash_of(read_asset(row, ServerAsset.POSTER))
            for item_id in (1, 3)
            if (row := await session.get(MediaItem, item_id)) is not None
        }
        season = await session.get(Season, 20)
    assert recorded[1] is not None
    assert recorded[3] is None
    assert season is not None
    assert season.folder_path == str(show / "Season 01")
    assert file_hash_of(read_asset(season, ServerAsset.SEASON_POSTER)) is not None


async def test_reconcile_reads_season_folders_only_for_season_posters(
    db_session: AsyncSession,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    app_config: Settings,
    database: Database,
) -> None:
    show = tmp_path / "Show"
    season_folder = show / "Season 01"
    season_folder.mkdir(parents=True)
    Image.new("RGB", (100, 150)).save(show / "poster.jpg")
    Image.new("RGB", (100, 150)).save(season_folder / "Season01.jpg")
    db_session.add_all(
        [
            MediaItem(
                id=1, media_type=MediaType.SHOW, title="Show", folder_path=str(show)
            ),
            Season(
                id=10, media_item_id=1, season_num=1, folder_path=str(season_folder)
            ),
        ]
    )
    await db_session.commit()
    local_assets = make_local_assets(
        app_config=app_config,
        database=database,
        image_workers=fast_fingerprints(monkeypatch, app_config=app_config),
    )
    listed: list[Path] = []
    scandir = os.scandir

    def recording(folder: Any) -> Any:
        # Removing the test's folders lists them by file descriptor.
        if isinstance(folder, Path):
            listed.append(folder)
        return scandir(folder)

    monkeypatch.setattr(os, "scandir", recording)

    async def recorded() -> tuple[bool, bool]:
        async with database.read_session() as session:
            item = await session.get_one(MediaItem, 1)
            season = await session.get_one(Season, 10)
            return (
                file_hash_of(read_asset(item, ServerAsset.POSTER)) is not None,
                file_hash_of(read_asset(season, ServerAsset.SEASON_POSTER)) is not None,
            )

    await local_assets.reconcile(
        kinds={ServerAsset.POSTER, ServerAsset.BACKGROUND}, source="assets.art"
    )
    assert listed == [show]
    assert await recorded() == (True, False)

    await local_assets.reconcile(kinds={ServerAsset.SEASON_POSTER}, source="assets.art")
    assert season_folder in listed
    assert await recorded() == (True, True)
