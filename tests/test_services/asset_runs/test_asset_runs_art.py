"""Source decisions and outcomes of Assets art runs."""

lazy from pathlib import Path
lazy from typing import Any, Never
lazy from unittest.mock import AsyncMock, Mock

lazy import pytest
lazy from sqlmodel.ext.asyncio.session import AsyncSession

lazy from overture.config import Settings
lazy from overture.db.ledger import (
    FileFacts,
    Selection,
    local_file,
    read_asset,
    select_art,
    selection,
)
lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.models.season import Season
lazy from overture.db.session import Database
lazy from overture.domain import (
    CURRENT_SELECTION,
    PERFECT_MATCH_ONLY,
    ArtRunSource,
    ArtType,
    MediaType,
    ServerAsset,
)
lazy from overture.schemas.art import ArtCandidate
lazy from overture.schemas.asset_runs import ArtRunRequest
lazy from overture.services.art import selection as selection_module
lazy from overture.services.art.match import (
    PERFECT_MATCH_MAX_DISTANCE,
    ArtMatch,
    ArtReference,
)
lazy from overture.services.art.matcher import ArtMatcher, ImageComparison
lazy from overture.services.art.selection import adopt_art
lazy from overture.services.asset_runs import run as asset_run
lazy from overture.services.asset_runs import sources as asset_sources
lazy from overture.services.asset_runs.plan import AssetPlan
lazy from overture.services.asset_runs.run import AssetRuns
lazy from overture.services.asset_runs.sources import ArtSources
lazy from overture.services.downloads.queue import JobTarget
lazy from overture.services.storage import media_files
lazy from overture.utils.art_urls import PublicArtUrl
lazy from overture.utils.errors import UpstreamError
lazy from tests.helpers.asset_run_helpers import (
    ArtRunWork,
    Context,
    enable_catalog,
    make_asset_runs,
    movie_item,
    planned_event,
    progress_logs,
    public_index,
    record_checked,
    record_downloads,
    use_art_work,
)
lazy from tests.helpers.factories import seed_asset
lazy from tests.helpers.media_servers import served_item
lazy from tests.helpers.runtime_helpers import (
    make_local_assets,
)

LOCAL_FILE = ArtReference("the local file", "0", "hash")


@pytest.mark.parametrize("fallback", [False, True])
async def test_source_failure_is_reported_even_when_a_later_source_matches(
    runs: AssetRuns,
    matcher: ArtMatcher,
    fallback: bool,
    monkeypatch: pytest.MonkeyPatch,
    database: Database,
) -> None:
    item = movie_item()
    index = public_index(
        1,
        youtube_id_overturedb="public-video" if fallback else None,
        poster_url="https://public.test/poster.jpg" if fallback else None,
    )

    async def fail(*_args: Any, **_kwargs: Any) -> Never:
        raise UpstreamError("source unavailable")

    context = Context(database)
    use_art_work(monkeypatch, ArtRunWork([(item, ArtType.POSTER, None)], index))
    monkeypatch.setattr(matcher, "match_item_art", fail)
    record_downloads(monkeypatch)
    checked = record_checked(monkeypatch)
    await context.run(
        runs.run,
        ArtRunRequest(
            source_order=[
                CURRENT_SELECTION,
                ArtRunSource.LOCAL_ART_MATCHING,
                ArtRunSource.OVERTUREDB,
            ]
        ),
    )
    logs = [str(line) for line in progress_logs(context)]
    target = "Movie (poster)"
    failed = "Local art matching: source unavailable"
    if fallback:
        # The failure is its own error line; the later source still decides.
        assert logs[0] == f"Error {target} - {failed}"
        assert logs[1].startswith(f"Queued {target} - OvertureDB ")
        assert logs[2:] == [f"Downloaded {target} - written to disk"]
    else:
        assert len(logs) == 1
        assert logs[0].startswith(f"Error {target} - {failed}")
        assert "OvertureDB has no" in logs[0]
    assert checked == ([1] if fallback else [])
    result = context.events[-1][1]
    assert result["log_targets"].get("Error", 0) == result["done"] == 1
    assert result["log_targets"].get("Queued", 0) == int(fallback)
    assert result["log_targets"].get("Downloaded", 0) == int(fallback)


@pytest.mark.parametrize(("movies", "line"), [(150, "300 assets"), (1, "2 assets")])
async def test_assets_art_targets_without_catalog_art_are_counted_in_one_step(
    movies: int,
    line: str,
    monkeypatch: pytest.MonkeyPatch,
    db_session: AsyncSession,
    *,
    app_config: Settings,
    database: Database,
) -> None:
    """Slots no catalog serves are decided while planning, in one line."""

    async def unexpected(*_args: object, **_kwargs: object) -> Never:
        raise AssertionError("planned targets are never read or matched")

    db_session.add_all(
        MediaItem(
            id=n,
            title=f"Movie {n}",
            media_type=MediaType.MOVIE,
            folder_path=f"/media/Movie {n}",
        )
        for n in range(1, movies + 1)
    )
    await enable_catalog(db_session)
    local_assets = make_local_assets(app_config=app_config, database=database)
    monkeypatch.setattr(local_assets, "reconcile", unexpected)
    monkeypatch.setattr(ArtSources, "_match", unexpected)

    context = Context(database)
    await context.run(
        make_asset_runs(
            local_assets=local_assets, app_config=app_config, database=database
        ).run,
        ArtRunRequest(source_order=[CURRENT_SELECTION, ArtRunSource.OVERTUREDB]),
    )

    assert progress_logs(context) == [f"No match {line} - OvertureDB has no entry"]
    planned = planned_event(context)
    assert planned["total"] == movies * 2
    assert planned["done"] == 0
    completed = context.events[-1][1]
    assert (
        completed["total"]
        == completed["done"]
        == completed["log_targets"].get("No match", 0)
        == movies * 2
    )


@pytest.mark.parametrize(
    ("found", "threshold", "expected"),
    [
        (
            ArtMatch(LOCAL_FILE, compared=5),
            10,
            (
                "No match Movie (poster) - Local art matching: nothing within "
                "distance 10 of the local file"
            ),
        ),
        (
            ArtMatch(LOCAL_FILE, errors=["TMDB artwork lookup failed"]),
            10,
            ("Error Movie (poster) - Local art matching: TMDB artwork lookup failed"),
        ),
    ],
)
async def test_assets_art_states_why_local_matching_produced_nothing(
    runs: AssetRuns,
    matcher: ArtMatcher,
    monkeypatch: pytest.MonkeyPatch,
    found: ArtMatch,
    threshold: int,
    expected: str,
    *,
    database: Database,
) -> None:
    item = movie_item()

    use_art_work(monkeypatch, ArtRunWork([(item, ArtType.POSTER, None)]))
    monkeypatch.setattr(matcher, "match_item_art", AsyncMock(return_value=found))

    context = Context(database)
    await context.run(
        runs.run,
        ArtRunRequest(
            source_order=[CURRENT_SELECTION, ArtRunSource.LOCAL_ART_MATCHING],
            threshold=threshold,
        ),
    )

    assert progress_logs(context) == [expected]


@pytest.mark.parametrize(
    ("on_disk", "reason"),
    [
        (True, "replaces the local file"),
        (False, "compared with the media server's image"),
    ],
)
async def test_local_match_queues_best_candidate_and_reports_incomplete_comparison(
    runs: AssetRuns,
    matcher: ArtMatcher,
    on_disk: bool,
    reason: str,
    monkeypatch: pytest.MonkeyPatch,
    database: Database,
) -> None:
    item = movie_item(art={"poster": {"file_hash": "hash"}} if on_disk else None)
    found = ArtMatch(
        LOCAL_FILE if on_disk else ArtReference("the media server's image", "0"),
        [
            ArtCandidate(
                url="https://images.test/best.jpg",
                source="TMDB",
                hamming=3,
                width=1000,
                height=1500,
            ),
            ArtCandidate(url="https://images.test/second.jpg", hamming=5),
        ],
        compared=2,
        errors=["could not compare 1 candidate"],
    )
    monkeypatch.setattr(matcher, "match_item_art", AsyncMock(return_value=found))
    queued = record_downloads(monkeypatch)
    use_art_work(monkeypatch, ArtRunWork([(item, ArtType.POSTER, None)]))
    checked = record_checked(monkeypatch)
    context = Context(database)

    await context.run(
        runs.run,
        ArtRunRequest(
            source_order=[CURRENT_SELECTION, ArtRunSource.LOCAL_ART_MATCHING],
            threshold=10,
        ),
    )

    assert queued == [
        JobTarget(ServerAsset.POSTER, "https://images.test/best.jpg", media_item_id=1)
    ]
    assert checked == [1]
    logs = progress_logs(context)
    assert logs[1:] == ["Downloaded Movie (poster) - written to disk"]
    assert logs[0].startswith("Queued Movie (poster) - ")
    assert reason in logs[0]
    assert "incomplete comparison: could not compare 1 candidate" in logs[0]
    assert context.events[-1][1]["log_targets"].get("Queued", 0) == 1


@pytest.mark.parametrize("adopted", [False, True])
async def test_perfect_match_adoption_rechecks_the_file_before_saving_selection(
    runs: AssetRuns,
    matcher: ArtMatcher,
    adopted: bool,
    monkeypatch: pytest.MonkeyPatch,
    database: Database,
) -> None:
    item = movie_item(art={"poster": {"file_hash": "hash", "fingerprint": "0"}})
    found = ArtMatch(
        LOCAL_FILE,
        [
            ArtCandidate(
                url="https://images.test/perfect.jpg", source="TMDB", perfect_match=True
            )
        ],
        compared=1,
    )
    match = AsyncMock(return_value=found)
    monkeypatch.setattr(matcher, "match_item_art", match)
    adopt = AsyncMock(return_value=adopted)
    emit = AsyncMock()
    queue = AsyncMock()
    monkeypatch.setattr(asset_sources, "adopt_art", adopt)
    monkeypatch.setattr(asset_run, "emit_library_item_upserted", emit)
    monkeypatch.setattr(asset_run, "queue_download", queue)
    use_art_work(monkeypatch, ArtRunWork([(item, ArtType.POSTER, None)]))
    checked = record_checked(monkeypatch)
    context = Context(database)

    await context.run(
        runs.run,
        ArtRunRequest(
            source_order=[CURRENT_SELECTION, ArtRunSource.LOCAL_ART_MATCHING],
            threshold=-1,
        ),
    )

    # A preview can sit a step away from the original it is identical to.
    assert match.call_args.kwargs["threshold"] == PERFECT_MATCH_MAX_DISTANCE
    adopt.assert_awaited_once()
    assert adopt.call_args.kwargs["verified"].file_hash == "hash"
    assert adopt.call_args.kwargs["url"] == "https://images.test/perfect.jpg"
    queue.assert_not_awaited()
    assert emit.await_count == int(adopted)
    assert checked == ([1] if adopted else [])
    logs = progress_logs(context)
    assert len(logs) == 1
    if adopted:
        assert logs[0] == (
            "Adopted Movie (poster) - perfect match from TMDB is identical to the "
            "local file; selection saved, nothing downloaded"
        )
    else:
        assert logs[0].startswith(
            "Skipped Movie (poster) - the art in place or its selection changed"
        )


async def test_failed_catalog_comparison_reports_error_without_stamping(
    runs: AssetRuns,
    matcher: ArtMatcher,
    monkeypatch: pytest.MonkeyPatch,
    database: Database,
) -> None:
    item = movie_item(art={"poster": {"file_hash": "hash", "fingerprint": "0"}})
    monkeypatch.setattr(
        matcher,
        "compare",
        AsyncMock(side_effect=UpstreamError("invalid image")),
    )
    use_art_work(
        monkeypatch,
        ArtRunWork(
            [(item, ArtType.POSTER, None)],
            public_index(1, poster_url="https://images.test/poster.jpg"),
        ),
    )
    checked = record_checked(monkeypatch)
    context = Context(database)

    await context.run(
        runs.run,
        ArtRunRequest(source_order=[CURRENT_SELECTION, ArtRunSource.OVERTUREDB]),
    )

    assert progress_logs(context) == [
        "Error Movie (poster) - OvertureDB: invalid image"
    ]
    assert checked == []
    assert context.events[-1][1]["log_targets"].get("Error", 0) == 1


@pytest.mark.parametrize(
    ("threshold", "log"),
    [
        (
            PERFECT_MATCH_ONLY,
            (
                "Skipped Movie (poster) - kept the local file: OvertureDB artwork "
                "is d=0 from the local file but not the same file; a match "
                "threshold of 0 or more takes it (a source ranked above "
                "Current selection would replace it)"
            ),
        ),
        (3, "Queued Movie (poster) - d=0 from OvertureDB; replaces the local file"),
    ],
)
async def test_overturedb_art_is_compared_with_the_local_file_as_local_matching_is(
    runs: AssetRuns,
    matcher: ArtMatcher,
    threshold: int,
    log: str,
    monkeypatch: pytest.MonkeyPatch,
    database: Database,
) -> None:
    """The same picture in another file is taken within the run's threshold."""
    item = movie_item(art={"poster": {"file_hash": "hash", "fingerprint": "0"}})
    monkeypatch.setattr(
        matcher,
        "compare",
        AsyncMock(return_value=ImageComparison(distance=0, identical=False)),
    )
    record_downloads(monkeypatch)
    use_art_work(
        monkeypatch,
        ArtRunWork(
            [(item, ArtType.POSTER, None)],
            public_index(1, poster_url="https://images.test/poster.jpg"),
        ),
    )
    context = Context(database)

    await context.run(
        runs.run,
        ArtRunRequest(
            source_order=[CURRENT_SELECTION, ArtRunSource.OVERTUREDB],
            threshold=threshold,
        ),
    )

    assert progress_logs(context)[0].startswith(log)


@pytest.mark.parametrize("failure_point", ["decision", "stamp"])
async def test_slot_failure_does_not_abort_later_targets(
    runs: AssetRuns,
    failure_point: str,
    monkeypatch: pytest.MonkeyPatch,
    database: Database,
) -> None:
    items = [movie_item(id=1, title="First"), movie_item(id=2, title="Second")]
    index = public_index(1)
    use_art_work(
        monkeypatch,
        ArtRunWork([(item, ArtType.POSTER, None) for item in items], index),
    )
    if failure_point == "stamp":
        monkeypatch.setattr(
            asset_run,
            "record_checks",
            AsyncMock(side_effect=OSError("disk unavailable")),
        )
    else:
        monkeypatch.setattr(
            type(index),
            "art",
            Mock(
                side_effect=[
                    ValueError("invalid slot"),
                    index.art(items[1], ArtType.POSTER, season=None),
                ]
            ),
        )
    context = Context(database)

    await context.run(
        runs.run,
        ArtRunRequest(source_order=[CURRENT_SELECTION, ArtRunSource.OVERTUREDB]),
    )

    [first, second, *rest] = progress_logs(context)
    assert second == "No match Second (poster) - OvertureDB has no entry"
    if failure_point == "stamp":
        assert rest == [
            "Error 2 assets - could not record the check time: disk unavailable"
        ]
    else:
        assert first.startswith("Error First (poster)")
    assert context.events[-1][1]["log_targets"].get("Error", 0) == 1


async def test_adoption_keeps_a_selection_saved_while_the_file_was_compared(
    tmp_path: Path, app_config: Settings, database: Database
) -> None:
    folder = tmp_path / "Movie"
    folder.mkdir()
    (folder / "poster.jpg").write_bytes(b"\xff\xd8\xff\xe0jpeg")
    storage = make_local_assets(app_config=app_config, database=database).asset_storage
    stored = media_files.stored_file(folder / "poster.jpg")
    assert stored is not None
    item = served_item(
        id=1, media_type=MediaType.MOVIE, title="Movie", folder_path=str(folder)
    )
    seed_asset(
        item,
        ArtType.POSTER,
        file_hash=stored.file_hash,
        file_mtime_ns=stored.mtime_ns,
        file_size=stored.size,
    )
    verified = local_file(read_asset(item, ServerAsset.POSTER))
    assert verified is not None
    saved = PublicArtUrl("https://image.tmdb.org/t/p/original/saved.jpg")
    select_art(item, ServerAsset.POSTER, saved, poster_style=None)
    async with database.write_session() as session:
        session.add(item)

    adopted = await adopt_art(
        1,
        ArtType.POSTER,
        season_id=None,
        url=PublicArtUrl("https://images.test/perfect.jpg"),
        verified=verified,
        planned=None,
        asset_storage=storage,
        database=database,
    )

    assert not adopted
    async with database.read_session() as session:
        row = await session.get(MediaItem, 1)
        assert row is not None
        assert selection(read_asset(row, ServerAsset.POSTER)) == Selection(url=saved)


async def test_a_failed_source_beside_a_declined_one_leaves_the_target_unchecked(
    runs: AssetRuns,
    matcher: ArtMatcher,
    monkeypatch: pytest.MonkeyPatch,
    database: Database,
) -> None:
    """Without the failed source's answer, the target is tried on the next run."""
    item = movie_item(art={"poster": {"file_hash": "hash", "fingerprint": "0"}})
    monkeypatch.setattr(
        matcher,
        "compare",
        AsyncMock(return_value=ImageComparison(distance=0, identical=False)),
    )
    monkeypatch.setattr(
        matcher, "match_item_art", AsyncMock(side_effect=UpstreamError("unavailable"))
    )
    use_art_work(
        monkeypatch,
        ArtRunWork(
            [(item, ArtType.POSTER, None)],
            public_index(1, poster_url="https://images.test/poster.jpg"),
        ),
    )
    checked = record_checked(monkeypatch)
    context = Context(database)

    await context.run(
        runs.run,
        ArtRunRequest(
            source_order=[
                CURRENT_SELECTION,
                ArtRunSource.OVERTUREDB,
                ArtRunSource.LOCAL_ART_MATCHING,
            ],
            threshold=PERFECT_MATCH_ONLY,
        ),
    )

    [log] = progress_logs(context)
    assert log.startswith("Error Movie (poster) - ")
    assert "Local art matching: unavailable" in log
    assert checked == []


@pytest.mark.parametrize("gone", ["item", "file", "item meanwhile"])
async def test_nothing_is_adopted_for_a_title_or_file_that_went(
    gone: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    app_config: Settings,
    database: Database,
) -> None:
    folder = tmp_path / "Movie"
    folder.mkdir()
    (folder / "poster.jpg").write_bytes(b"\xff\xd8\xff\xe0jpeg")
    stored = media_files.stored_file(folder / "poster.jpg")
    assert stored is not None
    async with database.write_session() as session:
        session.add(
            served_item(
                id=1, media_type=MediaType.MOVIE, title="Movie", folder_path=str(folder)
            )
        )
    if gone == "file":
        (folder / "poster.jpg").unlink()
    elif gone == "item meanwhile":
        resolve = selection_module.resolve_art_target
        asked: list[int] = []

        async def vanishing(*args: Any) -> Any:
            asked.append(1)
            return None if len(asked) > 1 else await resolve(*args)

        monkeypatch.setattr(selection_module, "resolve_art_target", vanishing)

    assert not await adopt_art(
        2 if gone == "item" else 1,
        ArtType.POSTER,
        season_id=None,
        url=PublicArtUrl("https://images.test/perfect.jpg"),
        verified=FileFacts(stored.file_hash, stored.mtime_ns, stored.size),
        planned=None,
        asset_storage=make_local_assets(
            app_config=app_config, database=database
        ).asset_storage,
        database=database,
    )


async def test_a_season_gone_since_planning_is_counted_as_left(
    runs: AssetRuns, monkeypatch: pytest.MonkeyPatch, *, database: Database
) -> None:
    async with database.write_session() as session:
        show = served_item(
            id=1,
            media_type=MediaType.SHOW,
            title="Show",
            folder_path="/shows/Show",
            server_item_id="s",
        )
        session.add(show)
        await session.flush()
        session.add(Season(id=5, media_item_id=1, season_num=1, episode_count=1))
    plan_run = asset_run.plan_run

    async def planned(*args: Any, **kwargs: Any) -> AssetPlan:
        plan = await plan_run(*args, **kwargs)
        async with database.write_session() as session:
            await session.delete(await session.get_one(Season, 5))
        return plan

    monkeypatch.setattr(asset_run, "plan_run", planned)
    context = Context(database)
    await context.run(
        runs.run,
        ArtRunRequest(
            art_types=[ArtType.SEASON_POSTER],
            source_order=[CURRENT_SELECTION, ArtRunSource.LOCAL_ART_MATCHING],
        ),
    )

    assert any(asset_run.LEFT_LIBRARY in line for line in progress_logs(context))


async def test_art_whose_slot_changed_meanwhile_is_left_unchecked(
    runs: AssetRuns, monkeypatch: pytest.MonkeyPatch, *, database: Database
) -> None:
    use_art_work(
        monkeypatch,
        ArtRunWork(
            [(movie_item(), ArtType.POSTER, None)],
            public_index(1, poster_url="https://db.example/poster.jpg"),
        ),
    )
    monkeypatch.setattr(asset_run, "queue_download", AsyncMock(return_value=None))
    checked = record_checked(monkeypatch)
    context = Context(database)

    await context.run(
        runs.run,
        ArtRunRequest(source_order=[CURRENT_SELECTION, ArtRunSource.OVERTUREDB]),
    )

    assert "the selection changed during the run" in progress_logs(context)[0]
    assert checked == []
