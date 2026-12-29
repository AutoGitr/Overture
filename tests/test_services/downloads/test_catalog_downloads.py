"""What the catalog fills in for titles a sync has just found."""

lazy from collections import Counter
lazy from typing import Any

lazy import pytest
lazy from sqlalchemy.exc import SQLAlchemyError
lazy from sqlmodel.ext.asyncio.session import AsyncSession

lazy from overture.db.ledger import set_needed
lazy from overture.db.models.catalog import StoredEntry
lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.models.season import Season
lazy from overture.db.session import Database
lazy from overture.domain import (
    IncrementalThemeOrder,
    JobOutcome,
    MediaType,
    ServerAsset,
)
lazy from overture.services.catalog.index import CatalogIndex
lazy from overture.services.downloads.catalog import (
    queue_overturedb_downloads_for_items,
)
lazy from overture.services.downloads.queue import DownloadQueue, JobTarget
lazy from overture.utils.locks import KeyedLock
lazy from tests.helpers.asset_run_helpers import enable_catalog
lazy from tests.helpers.factories import catalog_entry, seed_asset, seed_theme
lazy from tests.helpers.media_servers import served_item
lazy from tests.helpers.runtime_helpers import idle_downloads, queued_targets

POSTER = "https://image.tmdb.org/t/p/original/poster.jpg"
BACKGROUND = "https://image.tmdb.org/t/p/original/background.jpg"
OVERTUREDB = "overturedb0"
THEMERRDB = "themerrdb00"


def movie(item_id: int = 1) -> MediaItem:
    """A movie a sync has just found, with a folder and no files."""
    return served_item(
        id=item_id,
        server_item_id=str(item_id),
        media_type=MediaType.MOVIE,
        title=f"Movie {item_id}",
        tmdb_id=item_id,
        folder_path=f"/media/Movie {item_id}",
    )


def entry(item_id: int = 1, **fields: Any) -> StoredEntry:
    """What OvertureDB has for a movie."""
    return catalog_entry(tmdb_id=item_id, **fields)


async def seed(
    database: Database,
    *rows: MediaItem | Season | StoredEntry,
) -> None:
    async with database.write_session() as session:
        session.add_all(rows)
        await enable_catalog(session)


async def fill(
    database: Database,
    *item_ids: int,
    art: bool = True,
    themes: IncrementalThemeOrder = IncrementalThemeOrder.OFF,
    downloads: DownloadQueue | None = None,
) -> tuple[Counter[JobOutcome], dict[tuple[int | None, ServerAsset], str]]:
    """Fill the titles, and return the tally and what is queued for each slot."""
    downloads = downloads or idle_downloads()
    tally = await queue_overturedb_downloads_for_items(
        list(item_ids),
        include_art=art,
        theme_order=themes,
        downloads=downloads,
        asset_locks=KeyedLock[int | str](),
        database=database,
    )
    return tally, {
        (target.season_id or target.media_item_id, target.asset): target.source
        for target in queued_targets(downloads)
    }


async def test_a_title_gets_the_art_it_has_no_file_for(database: Database) -> None:
    half = movie(2)
    seed_asset(half, ServerAsset.POSTER, file_hash="in place")
    await seed(
        database,
        movie(1),
        half,
        movie(3),
        entry(1, poster_url=POSTER, background_url=BACKGROUND),
        entry(2, poster_url=POSTER, background_url=BACKGROUND),
    )

    # One title has no catalog entry, and one is gone.
    tally, queued = await fill(database, 1, 2, 3, 999)

    assert queued == {
        (1, ServerAsset.POSTER): POSTER,
        (1, ServerAsset.BACKGROUND): BACKGROUND,
        (2, ServerAsset.BACKGROUND): BACKGROUND,
    }
    assert +tally == {JobOutcome.QUEUED: 3}


async def test_a_show_gets_posters_for_the_seasons_it_has(database: Database) -> None:
    show = served_item(
        id=1,
        server_item_id="1",
        media_type=MediaType.SHOW,
        title="Show",
        tmdb_id=1,
        folder_path="/media/Show",
    )
    empty, complete, missing = (
        Season(id=10 + number, media_item_id=1, season_num=number, episode_count=count)
        for number, count in ((0, 0), (1, 5), (2, 8))
    )
    seed_asset(complete, ServerAsset.SEASON_POSTER, file_hash="in place")
    await seed(
        database,
        show,
        empty,
        complete,
        missing,
        catalog_entry(
            media_type=MediaType.SHOW,
            tmdb_id=1,
            seasons=dict.fromkeys(range(3), POSTER),
        ),
    )

    _, queued = await fill(database, 1)

    assert queued == {(12, ServerAsset.SEASON_POSTER): POSTER}


async def test_a_slot_something_else_is_filling_keeps_that_download(
    database: Database,
) -> None:
    await seed(database, movie(), entry(poster_url=POSTER))
    downloads = idle_downloads()
    async with database.write_session() as session:
        downloads.queue_job(
            session, JobTarget(ServerAsset.POSTER, "chosen", media_item_id=1), "Movie"
        )

    tally, queued = await fill(database, 1, downloads=downloads)

    assert queued == {(1, ServerAsset.POSTER): "chosen"}
    assert not +tally


@pytest.mark.parametrize(
    ("order", "offered", "queued"),
    [
        ("overturedb_themerrdb", (OVERTUREDB, THEMERRDB), OVERTUREDB),
        ("themerrdb_overturedb", (OVERTUREDB, THEMERRDB), THEMERRDB),
        ("overturedb_themerrdb", (None, THEMERRDB), THEMERRDB),
        ("overturedb_themerrdb", (None, None), None),
        ("off", (OVERTUREDB, THEMERRDB), None),
    ],
    ids=["OvertureDB first", "ThemerrDB first", "second source", "no theme", "off"],
)
async def test_a_title_gets_the_first_theme_in_the_order(
    database: Database,
    order: str,
    offered: tuple[str | None, str | None],
    queued: str | None,
) -> None:
    overturedb, themerrdb = offered
    await seed(
        database,
        movie(),
        entry(
            poster_url=POSTER,
            youtube_id_overturedb=overturedb,
            youtube_id_themerrdb=themerrdb,
        ),
    )

    _, downloads = await fill(
        database, 1, art=False, themes=IncrementalThemeOrder(order)
    )

    assert downloads == ({(1, ServerAsset.THEME): queued} if queued else {})


async def test_a_theme_in_place_or_not_needed_is_left_alone(
    database: Database,
) -> None:
    known, unknown, silent = movie(1), movie(2), movie(3)
    seed_theme(known, "chosen00000", file_hash="in place")
    seed_theme(unknown, None, file_hash="in place")
    # OvertureDB says the title has no theme, and its setting trusts that.
    set_needed(silent, ServerAsset.THEME, needed=False)
    offers = [entry(item_id, youtube_id_themerrdb=THEMERRDB) for item_id in (1, 2, 3)]
    await seed(database, known, unknown, silent, *offers)

    _, queued = await fill(
        database, 1, 2, 3, themes=IncrementalThemeOrder.OVERTUREDB_THEMERRDB
    )

    assert queued == {}


async def test_a_title_that_fails_is_counted_and_the_rest_are_filled(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    await seed(
        database,
        movie(1),
        movie(2),
        entry(1, poster_url=POSTER),
        entry(2, poster_url=POSTER),
    )
    commit = AsyncSession.commit
    failures = [SQLAlchemyError("Commit failed")]

    async def fail_first(session: AsyncSession) -> None:
        if failures:
            raise failures.pop()
        await commit(session)

    monkeypatch.setattr(AsyncSession, "commit", fail_first)

    tally, queued = await fill(database, 1, 2)

    assert tally == {JobOutcome.ERROR: 1, JobOutcome.QUEUED: 1}
    assert queued == {(2, ServerAsset.POSTER): POSTER}


async def test_a_title_matched_again_meanwhile_gets_nothing(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    await seed(database, movie(), entry(poster_url=POSTER))
    build = CatalogIndex.build

    async def matched(session: AsyncSession, items: list[MediaItem]) -> CatalogIndex:
        async with database.write_session() as write:
            (await write.get_one(MediaItem, 1)).tmdb_id = 604
        return await build(session, items)

    monkeypatch.setattr(CatalogIndex, "build", matched)

    _, queued = await fill(database, 1)

    assert queued == {}
