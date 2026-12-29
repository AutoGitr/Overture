"""One request removes an asset from every record it names, each on its own."""

lazy from collections.abc import Collection
lazy from pathlib import Path

lazy import pytest

lazy from overture.config import Settings
lazy from overture.db.ledger import read_asset
lazy from overture.db.models.media_collection import MediaCollection
lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.models.season import Season
lazy from overture.db.session import Database
lazy from overture.domain import ArtType, CollectionPosterStyle, MediaType, ServerAsset
lazy from overture.schemas.removal import (
    AssetRemoval,
    AssetRemovalRequest,
    AssetRemovalResult,
    RemovableAsset,
    RemovalTarget,
)
lazy from overture.services.downloads.queue import JobTarget
lazy from overture.services.removal import NO_COLLECTION_ART_FILE
lazy from tests.helpers.collection_helpers import managing_rule, stored_collection
lazy from tests.helpers.factories import seed_asset, seed_theme, theme_of
lazy from tests.helpers.runtime_helpers import make_runtime, queued_targets

ART = "https://image.tmdb.org/t/p/original/a.jpg"


@pytest.mark.parametrize(
    ("asset", "season_id", "cancelled"),
    [
        ("art", None, {ServerAsset.POSTER, ServerAsset.SEASON_POSTER}),
        ("poster", None, {ServerAsset.POSTER}),
        ("season_poster", 5, {ServerAsset.SEASON_POSTER}),
        ("theme", None, {ServerAsset.THEME}),
    ],
)
async def test_a_title_loses_what_is_named_and_its_download_alone(
    tmp_path: Path,
    app_config: Settings,
    database: Database,
    asset: RemovableAsset,
    season_id: int | None,
    cancelled: Collection[ServerAsset],
) -> None:
    runtime = make_runtime(
        config_dir=tmp_path, app_config=app_config, database=database
    )
    async with database.write_session() as session:
        for number in (1, 2):
            show = MediaItem(id=number, media_type=MediaType.SHOW, title="Show")
            session.add(seed_theme(show, "abcDEF123_4"))
            seed_asset(show, ArtType.POSTER, url=ART)
        await session.flush()
        season = Season(id=5, media_item_id=1, season_num=1)
        seed_asset(season, ArtType.SEASON_POSTER, url=ART)
        other = Season(id=6, media_item_id=1, season_num=2)
        seed_asset(other, ArtType.SEASON_POSTER, url=ART)
        session.add_all([season, other])
        targets = [
            JobTarget(ServerAsset.POSTER, ART, media_item_id=1),
            JobTarget(ServerAsset.THEME, "abcDEF123_4", media_item_id=1),
            JobTarget(ServerAsset.SEASON_POSTER, ART, media_item_id=1, season_id=5),
            JobTarget(ServerAsset.SEASON_POSTER, ART, media_item_id=1, season_id=6),
            JobTarget(ServerAsset.POSTER, ART, media_item_id=2),
        ]
        for target in targets:
            runtime.downloads.queue_job(session, target, "Show")

    result = await runtime.removals.run(
        AssetRemovalRequest(
            target=RemovalTarget(asset=asset, item_ids=[1], season_id=season_id),
            removal=AssetRemoval(),
        )
    )

    assert result == AssetRemovalResult(ids=[1])
    assert queued_targets(runtime.downloads) == [
        target
        for target in targets
        if target.media_item_id == 2
        or target.asset not in cancelled
        or (season_id is not None and target.season_id != season_id)
    ]
    async with database.read_session() as session:
        for number in (1, 2):
            show = await session.get_one(MediaItem, number)
            removed = cancelled if number == 1 else ()
            assert (read_asset(show, ServerAsset.POSTER).url is None) is (
                ServerAsset.POSTER in removed
            )
            assert (theme_of(show).youtube_id is None) is (ServerAsset.THEME in removed)
        for number in (5, 6):
            season = await session.get_one(Season, number)
            assert (read_asset(season, ServerAsset.SEASON_POSTER).url is None) is (
                ServerAsset.SEASON_POSTER in cancelled and season_id in (None, number)
            )


async def test_a_record_that_fails_leaves_the_others_removed(
    tmp_path: Path, app_config: Settings, database: Database
) -> None:
    runtime = make_runtime(
        config_dir=tmp_path, app_config=app_config, database=database
    )
    async with database.write_session() as session:
        for number in (1, 2):
            item = MediaItem(id=number, media_type=MediaType.MOVIE, title="Movie")
            session.add(seed_theme(item, "abcDEF123_4"))

    result = await runtime.removals.run(
        AssetRemovalRequest(
            target=RemovalTarget(asset="theme", item_ids=[1, 999, 2]),
            removal=AssetRemoval(),
        )
    )

    assert result.ids == [1, 2]
    assert list(result.errors) == [999]


@pytest.mark.parametrize(
    ("asset", "kept"),
    [
        ("art", {ServerAsset.THEME}),
        ("poster", {ServerAsset.BACKGROUND, ServerAsset.THEME}),
        ("theme", {ServerAsset.POSTER, ServerAsset.BACKGROUND}),
    ],
)
async def test_a_collection_loses_what_is_named_alone(
    tmp_path: Path,
    app_config: Settings,
    database: Database,
    asset: RemovableAsset,
    kept: Collection[ServerAsset],
) -> None:
    runtime = make_runtime(
        config_dir=tmp_path, app_config=app_config, database=database
    )
    async with database.write_session() as session:
        row = stored_collection(id=1, title="Saga")
        row.rule = managing_rule(1)
        seed_asset(
            row,
            ArtType.POSTER,
            url=ART,
            poster_style=CollectionPosterStyle.INDIVIDUAL,
        )
        seed_asset(row, ArtType.BACKGROUND, url=ART)
        session.add(seed_theme(row, "abcDEF123_4"))

    result = await runtime.removals.run(
        AssetRemovalRequest(
            target=RemovalTarget(asset=asset, collection_ids=[1]),
            removal=AssetRemoval(),
        )
    )

    assert result == AssetRemovalResult(ids=[1])
    async with database.read_session() as session:
        row = await session.get_one(MediaCollection, 1)
        assert {
            kind
            for kind in (ServerAsset.POSTER, ServerAsset.BACKGROUND, ServerAsset.THEME)
            if (held := read_asset(row, kind)).url or held.youtube_id
        } == kept


async def test_what_cannot_be_removed_says_why(
    tmp_path: Path, app_config: Settings, database: Database
) -> None:
    runtime = make_runtime(
        config_dir=tmp_path, app_config=app_config, database=database
    )

    result = await runtime.removals.run(
        AssetRemovalRequest(
            target=RemovalTarget(asset="art", collection_ids=[1]),
            removal=AssetRemoval(delete_file=True),
        )
    )

    assert result == AssetRemovalResult(errors={1: NO_COLLECTION_ART_FILE})
