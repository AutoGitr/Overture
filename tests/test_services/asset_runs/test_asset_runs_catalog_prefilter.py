"""Coverage for planning out run targets OvertureDB cannot serve."""

lazy from typing import Any

lazy import pytest
lazy from sqlmodel.ext.asyncio.session import AsyncSession

lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.session import Database
lazy from overture.domain import (
    CURRENT_SELECTION,
    ArtRunSource,
    ArtType,
    JobOutcome,
    MediaType,
    ServerAsset,
    ThemeRunSource,
)
lazy from overture.schemas.asset_runs import ArtRunRequest, ThemeRunRequest
lazy from overture.services.asset_runs.plan import (
    KEPT_IN_PLACE,
    SAVED_SELECTION,
    plan_run,
)
lazy from overture.services.asset_runs.support import record_checks
lazy from overture.services.downloads.targets import Target
lazy from tests.helpers.asset_run_helpers import (
    decided,
    disable_catalog,
    enable_catalog,
    visits,
)
lazy from tests.helpers.factories import (
    catalog_entry,
    make_season,
    seed_theme,
)
lazy from tests.helpers.media_servers import make_item
lazy from tests.helpers.runtime_helpers import row_id

NO_ENTRY = (JobOutcome.NO_MATCH, "OvertureDB has no entry")
DISABLED = (JobOutcome.SKIPPED, "OvertureDB is disabled")
#: The stored facts of a slot's file on disk.
RECORDED = {"file_hash": "recorded", "file_mtime_ns": 1, "file_size": 1}


def no_art(art_type: ArtType) -> tuple[JobOutcome, str]:
    """Return the planned outcome of a slot an OvertureDB entry lacks."""
    return JobOutcome.NO_MATCH, f"OvertureDB has no {art_type.label}"


#: The planned outcome of a saved selection no source ranks above.
KEPT = (JobOutcome.SKIPPED, SAVED_SELECTION)


def _movie(name: str, **overrides: Any) -> MediaItem:
    return make_item(
        id=None,
        title=name,
        server_item_id=name,
        library_id="1:lib-1",
        folder_path=f"/media/{name}",
        **overrides,
    )


@pytest.mark.parametrize("missing", [False, True])
@pytest.mark.parametrize("served", [False, True])
async def test_saved_url_is_skipped_unless_its_file_is_missing(
    db_session: AsyncSession,
    *,
    database: Database,
    missing: bool,
    served: bool,
) -> None:
    """Only a missing file visits a saved URL; otherwise it is kept."""
    await enable_catalog(db_session)

    item = _movie(
        "Saved",
        tmdb_id=4,
        art={
            "poster": {"url": "https://saved.test/p.jpg"}
            | ({} if missing else RECORDED)
        },
    )
    db_session.add(item)
    if served:
        db_session.add(catalog_entry(tmdb_id=4, poster_url="https://db.test/p.jpg"))
    await db_session.commit()

    plan = await plan_run(
        ArtRunRequest(
            art_types=[ArtType.POSTER],
            source_order=[CURRENT_SELECTION, ArtRunSource.OVERTUREDB],
        ),
        database=database,
    )

    assert len(visits(plan)) == int(missing)
    assert decided(plan) == ({} if missing else {KEPT: 1})


async def test_partial_catalog_entry_drops_only_the_slots_it_lacks(
    db_session: AsyncSession,
    *,
    database: Database,
) -> None:
    """Media-server URLs saved by sync never hide that the catalog lacks a slot."""
    await enable_catalog(db_session)

    server_art = {
        "poster": {"url": "https://server.test/p.jpg", **RECORDED},
        "background": {"url": "https://server.test/b.jpg", **RECORDED},
    }
    show = _movie(
        "Show",
        media_type=MediaType.SHOW,
        tvdb_id=13,
        art=server_art,
    )
    db_session.add(show)
    public_show = catalog_entry(
        media_type=MediaType.SHOW,
        tmdb_id=None,
        tvdb_id=13,
        poster_url="https://db.test/p.jpg",
        seasons={1: "https://db.test/s1.jpg"},
    )
    db_session.add(public_show)
    await db_session.commit()
    seasons = [
        make_season(id=None, media_item_id=row_id(show), season_num=n, episode_count=1)
        for n in (1, 2)
    ]
    db_session.add_all(seasons)
    await db_session.commit()

    plan = await plan_run(
        ArtRunRequest(
            art_types=list(ArtType),
            source_order=[ArtRunSource.OVERTUREDB, CURRENT_SELECTION],
        ),
        database=database,
    )
    assert visits(plan) == {
        row_id(show): (
            (ArtType.POSTER, None),
            (ArtType.SEASON_POSTER, row_id(seasons[0])),
        )
    }
    # OvertureDB may replace the server's background but has none: it stays.
    assert decided(plan) == {
        (
            JobOutcome.SKIPPED,
            f"saved selection kept: {no_art(ArtType.BACKGROUND)[1]}",
        ): 1,
        no_art(ArtType.SEASON_POSTER): 1,
    }

    plan = await plan_run(
        ArtRunRequest(
            art_types=list(ArtType),
            source_order=[CURRENT_SELECTION, ArtRunSource.OVERTUREDB],
        ),
        database=database,
    )
    assert visits(plan) == {
        row_id(show): ((ArtType.SEASON_POSTER, row_id(seasons[0])),)
    }
    # Kept first, the server's poster and background stay whatever OvertureDB holds.
    assert decided(plan) == {KEPT: 2, no_art(ArtType.SEASON_POSTER): 1}


async def test_season_posters_are_matched_by_season_num(
    db_session: AsyncSession,
    *,
    database: Database,
) -> None:
    await enable_catalog(db_session)

    show = _movie("Show", media_type=MediaType.SHOW, tvdb_id=7)
    db_session.add(show)
    public_show = catalog_entry(
        media_type=MediaType.SHOW, tvdb_id=7, seasons={2: "https://db.test/s2.jpg"}
    )
    db_session.add(public_show)
    await db_session.commit()

    seasons = [
        make_season(id=None, media_item_id=row_id(show), season_num=n, episode_count=3)
        for n in (1, 2)
    ]
    db_session.add_all(seasons)
    await db_session.commit()

    plan = await plan_run(
        ArtRunRequest(
            art_types=[ArtType.SEASON_POSTER],
            source_order=[CURRENT_SELECTION, ArtRunSource.OVERTUREDB],
        ),
        database=database,
    )

    assert visits(plan) == {
        row_id(show): ((ArtType.SEASON_POSTER, row_id(seasons[1])),)
    }
    assert decided(plan) == {no_art(ArtType.SEASON_POSTER): 1}


async def test_theme_run_drops_items_without_a_catalog_video_id(
    db_session: AsyncSession,
    *,
    database: Database,
) -> None:
    await enable_catalog(db_session)

    served = _movie("Served", tmdb_id=9)
    absent = _movie("Absent", tmdb_id=10)
    saved = seed_theme(
        _movie("Saved", tmdb_id=11),
        "already-known",
        file_hash="recorded",
    )
    saved_absent = seed_theme(
        _movie("SavedAbsent", tmdb_id=14),
        "already-known",
        file_hash="recorded",
    )
    db_session.add_all([served, absent, saved, saved_absent])
    db_session.add_all(
        [
            catalog_entry(tmdb_id=9, youtube_id_overturedb="yt-served"),
            catalog_entry(tmdb_id=11, youtube_id_overturedb="yt-saved"),
            catalog_entry(tmdb_id=14, youtube_id_themerrdb="yt-themerrdb"),
        ]
    )
    await db_session.commit()

    params = ThemeRunRequest(
        source_order=[CURRENT_SELECTION, ThemeRunSource.OVERTUREDB]
    )
    plan = await plan_run(params, database=database)

    assert visits(plan) == {row_id(served): ((ServerAsset.THEME, None),)}
    # The saved themes are kept, whatever OvertureDB holds.
    assert decided(plan) == {KEPT: 2, NO_ENTRY: 1}


async def test_checking_a_season_stamps_its_title_too(
    db_session: AsyncSession,
    *,
    database: Database,
) -> None:

    item = make_item(id=None, media_type=MediaType.SHOW, title="Stamped", tmdb_id=12)
    db_session.add(item)
    await db_session.commit()
    season = make_season(id=None, media_item_id=row_id(item), season_num=1)
    db_session.add(season)
    await db_session.commit()

    await record_checks(
        [Target(season, ServerAsset.SEASON_POSTER, item)], database=database
    )
    await db_session.refresh(item)
    await db_session.refresh(season)

    assert item.last_matched_at is not None
    assert season.last_matched_at is not None


async def test_saved_selection_that_is_the_catalog_choice_says_so(
    db_session: AsyncSession,
    *,
    database: Database,
) -> None:
    await enable_catalog(db_session)

    url = "https://db.test/p.jpg"
    db_session.add(
        _movie(
            "Same",
            tmdb_id=15,
            art={"poster": {"url": url, **RECORDED}},
        )
    )
    db_session.add(catalog_entry(tmdb_id=15, poster_url=url))
    await db_session.commit()

    plan = await plan_run(
        ArtRunRequest(
            art_types=[ArtType.POSTER],
            source_order=[ArtRunSource.OVERTUREDB, CURRENT_SELECTION],
        ),
        database=database,
    )

    assert decided(plan) == {
        (
            JobOutcome.SKIPPED,
            "saved selection is already the OvertureDB artwork",
        ): 1
    }


@pytest.mark.parametrize("mode", ["kept", "missing", "replaced"])
async def test_a_disabled_catalog_skips_all_but_saved_restores(
    db_session: AsyncSession,
    *,
    database: Database,
    mode: str,
) -> None:
    """Nothing is a no match while the catalog is off; restoring needs no catalog.

    *mode* says whether the saved selection is kept (Current selection
    first), missing from disk, or one OvertureDB may replace.
    """
    await disable_catalog(db_session)
    recorded = {} if mode == "missing" else RECORDED
    saved = seed_theme(
        _movie(
            "Saved",
            tmdb_id=16,
            art={"poster": {"url": "https://saved.test/p.jpg", **recorded}},
        ),
        "saved-video",
        file_hash=None if mode == "missing" else "recorded",
    )
    db_session.add_all([saved, _movie("Unsaved", tmdb_id=17)])
    db_session.add(
        catalog_entry(
            tmdb_id=17,
            poster_url="https://db.test/p.jpg",
            youtube_id_overturedb="yt",
        )
    )
    await db_session.commit()

    def order(source: ArtRunSource | ThemeRunSource) -> list[Any]:
        return (
            [source, CURRENT_SELECTION]
            if mode == "replaced"
            else [CURRENT_SELECTION, source]
        )

    art = await plan_run(
        ArtRunRequest(
            art_types=[ArtType.POSTER], source_order=order(ArtRunSource.OVERTUREDB)
        ),
        database=database,
    )
    themes = await plan_run(
        ThemeRunRequest(source_order=order(ThemeRunSource.OVERTUREDB)),
        database=database,
    )

    restored = mode == "missing"
    assert visits(art) == (
        {row_id(saved): ((ArtType.POSTER, None),)} if restored else {}
    )
    assert visits(themes) == (
        {row_id(saved): ((ServerAsset.THEME, None),)} if restored else {}
    )
    kept = {
        "kept": {(JobOutcome.SKIPPED, SAVED_SELECTION): 1},
        "missing": {},
        "replaced": {(JobOutcome.SKIPPED, f"saved selection kept: {DISABLED[1]}"): 1},
    }[mode]
    assert decided(art) == decided(themes) == {DISABLED: 1, **kept}


@pytest.mark.parametrize("replacing", [False, True], ids=["kept", "replacing"])
async def test_a_theme_in_place_is_kept_when_no_catalog_replaces_it(
    db_session: AsyncSession,
    *,
    database: Database,
    replacing: bool,
) -> None:
    """A theme nothing selects is held like a saved one, whatever OvertureDB has."""
    await enable_catalog(db_session)
    db_session.add(seed_theme(_movie("Movie", tmdb_id=19), file_hash="h"))
    await db_session.commit()

    plan = await plan_run(
        ThemeRunRequest(
            source_order=[ThemeRunSource.OVERTUREDB, CURRENT_SELECTION]
            if replacing
            else [CURRENT_SELECTION, ThemeRunSource.OVERTUREDB]
        ),
        database=database,
    )

    assert visits(plan) == {}
    assert decided(plan) == {
        (
            JobOutcome.SKIPPED,
            f"kept the theme in place: {NO_ENTRY[1]}" if replacing else KEPT_IN_PLACE,
        ): 1
    }
