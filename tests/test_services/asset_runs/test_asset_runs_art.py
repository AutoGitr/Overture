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
    RecentUnit,
    ServerAsset,
)
lazy from overture.jobs.results import log_page
lazy from overture.schemas.art import ArtCandidate, ArtMatchResponse, MatchReference
lazy from overture.schemas.asset_runs import ArtRunRequest
lazy from overture.services.art import selection as selection_module
lazy from overture.services.art.collection_art import CollectionArtService
lazy from overture.services.art.matcher import ArtMatchOutcome, ImageComparison
lazy from overture.services.art.perfect_match import PERFECT_MATCH_MAX_DISTANCE
lazy from overture.services.art.selection import adopt_art
lazy from overture.services.asset_runs import run as asset_run
lazy from overture.services.asset_runs import sources as asset_sources
lazy from overture.services.asset_runs.plan import SAVED_SELECTION, AssetPlan
lazy from overture.services.asset_runs.sources import ArtSources
lazy from overture.services.asset_runs.support import (
    LEFT_LIBRARY,
    SelectionChangedError,
)
lazy from overture.services.downloads.queue import JobTarget
lazy from overture.services.storage import media_files
lazy from overture.utils.art_urls import PublicArtUrl
lazy from overture.utils.errors import UpstreamError
lazy from overture.utils.time import utc_now
lazy from tests.helpers.asset_run_helpers import (
    ArtRunWork,
    Context,
    art_matcher,
    as_job_context,
    bind_stamper,
    enable_catalog,
    make_run_downloads,
    movie_item,
    planned_event,
    progress_logs,
    public_index,
    use_art_work,
)
lazy from tests.helpers.factories import seed_asset
lazy from tests.helpers.media_servers import served_item
lazy from tests.helpers.runtime_helpers import (
    make_local_assets,
    quiet_candidates,
    unused,
)


@pytest.mark.parametrize("fallback", [False, True])
async def test_source_failure_is_reported_even_when_a_later_source_matches(
    fallback: bool,
    monkeypatch: pytest.MonkeyPatch,
    app_config: Settings,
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

    async def queue(*_args: Any, **_kwargs: Any) -> bool:
        return True

    context = Context(database)
    downloads = make_run_downloads(app_config=app_config, database=database)
    matcher = art_matcher(app_config=app_config, database=database)
    use_art_work(monkeypatch, ArtRunWork([(item, ArtType.POSTER, None)], index))
    monkeypatch.setattr(matcher, "match_item_art", fail)
    monkeypatch.setattr(asset_run, "queue_download", queue)
    stamper = bind_stamper(monkeypatch)
    await asset_run.run_art(
        as_job_context(context),
        ArtRunRequest(
            source_order=[
                CURRENT_SELECTION,
                ArtRunSource.LOCAL_ART_MATCHING,
                ArtRunSource.OVERTUREDB,
            ]
        ),
        **downloads,
        art_matcher=matcher,
        art=unused(CollectionArtService),
        candidates=quiet_candidates(app_config=app_config, database=database),
        local_assets=make_local_assets(app_config=app_config, database=database),
        app_config=app_config,
        database=database,
    )
    logs = [str(line) for line in progress_logs(context)]
    target = "Movie (poster)"
    failed = "Local art matching: source unavailable"
    if fallback:
        # The failure is its own error line; the later source still decides.
        assert logs[0] == f"Error {target} - {failed}"
        assert logs[1].startswith(f"Queued {target} - OvertureDB ")
        assert len(logs) == 2
    else:
        assert len(logs) == 1
        assert logs[0].startswith(f"Error {target} - {failed}")
        assert "OvertureDB has no" in logs[0]
    assert stamper.checked == ([1] if fallback else [])
    result = context.events[-1][1]
    assert result["log_targets"].get("Error", 0) == result["done"] == 1
    assert result["log_targets"].get("Queued", 0) == int(fallback)
    assert result["log_targets"].get("Downloaded", 0) == 0


async def test_assets_art_uses_source_order_and_skips_local_when_overturedb_matches(
    monkeypatch: pytest.MonkeyPatch, *, app_config: Settings, database: Database
) -> None:
    item = movie_item()
    queued: list[str | None] = []

    async def unexpected_local(*_args: object, **_kwargs: object) -> Never:
        raise AssertionError("local source should not run after OvertureDB matched")

    async def fake_queue(target: JobTarget, **_kwargs: Any) -> bool:
        queued.append(target.target_url)
        return True

    use_art_work(
        monkeypatch,
        ArtRunWork(
            [(item, ArtType.POSTER, None)],
            public_index(1, poster_url="https://db.example/poster.jpg"),
        ),
    )
    monkeypatch.setattr(ArtSources, "_match_title", unexpected_local)
    monkeypatch.setattr(asset_run, "queue_download", fake_queue)
    bind_stamper(monkeypatch)

    context = Context(database)
    await asset_run.run_art(
        as_job_context(context),
        ArtRunRequest(
            source_order=[
                CURRENT_SELECTION,
                ArtRunSource.OVERTUREDB,
                ArtRunSource.LOCAL_ART_MATCHING,
            ]
        ),
        **make_run_downloads(app_config=app_config, database=database),
        art_matcher=art_matcher(app_config=app_config, database=database),
        art=unused(CollectionArtService),
        candidates=quiet_candidates(app_config=app_config, database=database),
        local_assets=make_local_assets(app_config=app_config, database=database),
        app_config=app_config,
        database=database,
    )

    assert queued == ["https://db.example/poster.jpg"]
    assert progress_logs(context) == ["Queued Movie (poster) - OvertureDB artwork"]
    completed = context.events[-1][1]
    assert completed["log_targets"].get("Queued", 0) == 1
    persisted = await log_page(database, str(completed["run_id"]), 0, 100)
    assert [entry.format() for entry in persisted.items] == progress_logs(context)
    assert persisted.total == sum(completed["log_outcomes"].values())


async def test_assets_art_overturedb_only_no_matches_when_source_unavailable(
    monkeypatch: pytest.MonkeyPatch, *, app_config: Settings, database: Database
) -> None:
    item = movie_item()

    async def unexpected_local(*_args: object, **_kwargs: object) -> Never:
        raise AssertionError("local source should not run when it is not enabled")

    use_art_work(monkeypatch, ArtRunWork([(item, ArtType.POSTER, None)]))
    monkeypatch.setattr(ArtSources, "_match_title", unexpected_local)
    bind_stamper(monkeypatch)

    context = Context(database)
    await asset_run.run_art(
        as_job_context(context),
        ArtRunRequest(source_order=[CURRENT_SELECTION, ArtRunSource.OVERTUREDB]),
        **make_run_downloads(app_config=app_config, database=database),
        art_matcher=art_matcher(app_config=app_config, database=database),
        art=unused(CollectionArtService),
        candidates=quiet_candidates(app_config=app_config, database=database),
        local_assets=make_local_assets(app_config=app_config, database=database),
        app_config=app_config,
        database=database,
    )

    assert progress_logs(context) == [
        "No match Movie (poster) - OvertureDB has no entry"
    ]
    completed = context.events[-1][1]
    assert completed["log_targets"].get("No match", 0) == 1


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
    monkeypatch.setattr(ArtSources, "_match_title", unexpected)
    bind_stamper(monkeypatch)

    context = Context(database)
    await asset_run.run_art(
        as_job_context(context),
        ArtRunRequest(source_order=[CURRENT_SELECTION, ArtRunSource.OVERTUREDB]),
        **make_run_downloads(app_config=app_config, database=database),
        art_matcher=art_matcher(app_config=app_config, database=database),
        art=unused(CollectionArtService),
        candidates=quiet_candidates(app_config=app_config, database=database),
        local_assets=local_assets,
        app_config=app_config,
        database=database,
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


async def test_assets_art_saved_incomplete_selection_queues_download_without_rematch(
    monkeypatch: pytest.MonkeyPatch, *, app_config: Settings, database: Database
) -> None:
    item = movie_item(art={"poster": {"url": "saved-url"}})
    queued: list[str | None] = []

    async def unexpected_source(*_args: object, **_kwargs: object) -> Never:
        raise AssertionError("sources should not run for saved incomplete selections")

    async def fake_queue(target: JobTarget, **_kwargs: Any) -> bool:
        queued.append(target.target_url)
        return True

    use_art_work(monkeypatch, ArtRunWork([(item, ArtType.POSTER, None)]))
    monkeypatch.setattr(ArtSources, "_match_title", unexpected_source)
    monkeypatch.setattr(asset_run, "queue_download", fake_queue)
    bind_stamper(monkeypatch)

    context = Context(database)
    await asset_run.run_art(
        as_job_context(context),
        ArtRunRequest(),
        **make_run_downloads(app_config=app_config, database=database),
        art_matcher=art_matcher(app_config=app_config, database=database),
        art=unused(CollectionArtService),
        candidates=quiet_candidates(app_config=app_config, database=database),
        local_assets=make_local_assets(app_config=app_config, database=database),
        app_config=app_config,
        database=database,
    )

    assert queued == ["saved-url"]
    log = progress_logs(context)[-1]
    assert isinstance(log, str)
    assert log == (
        "Queued Movie (poster) - restores the saved selection; local file missing"
    )


async def test_assets_art_complete_targets_are_skipped_without_download(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    app_config: Settings,
    database: Database,
) -> None:
    item = movie_item(
        art={
            "poster": {
                "url": "https://x/poster.jpg",
                "file_hash": "h",
                "file_mtime_ns": 1,
                "file_size": 14,
            }
        }
    )

    item.folder_path = str(tmp_path)
    (tmp_path / "poster.jpg").write_bytes(b"existing asset")

    async def unexpected_call(*_args: object, **_kwargs: object) -> Never:
        raise AssertionError("complete targets should not be matched or downloaded")

    use_art_work(monkeypatch, ArtRunWork([(item, ArtType.POSTER, None)]))
    monkeypatch.setattr(ArtSources, "_match_title", unexpected_call)
    monkeypatch.setattr(asset_run, "queue_download", unexpected_call)

    context = Context(database)
    await asset_run.run_art(
        as_job_context(context),
        ArtRunRequest(),
        **make_run_downloads(app_config=app_config, database=database),
        art_matcher=art_matcher(app_config=app_config, database=database),
        art=unused(CollectionArtService),
        candidates=quiet_candidates(app_config=app_config, database=database),
        local_assets=make_local_assets(app_config=app_config, database=database),
        app_config=app_config,
        database=database,
    )

    assert progress_logs(context) == [f"Skipped Movie (poster) - {SAVED_SELECTION}"]
    completed = context.events[-1][1]
    assert completed["log_targets"].get("Skipped", 0) == 1
    assert completed["log_targets"].get("Queued", 0) == 0


@pytest.mark.parametrize(
    ("match_result", "threshold", "expected"),
    [
        (
            ArtMatchResponse(total_compared=5, prefiltered=3),
            10,
            (
                "No match Movie (poster) - Local art matching: nothing within "
                "distance 10, 3 rejected on size or aspect ratio"
            ),
        ),
        (
            ArtMatchResponse(total_compared=5),
            -1,
            "No match Movie (poster) - Local art matching: no perfect match",
        ),
        (
            ArtMatchResponse(prefiltered=4),
            10,
            (
                "No match Movie (poster) - Local art matching: all 4 candidates "
                "rejected on size or aspect ratio"
            ),
        ),
        (
            ArtMatchResponse(),
            10,
            (
                "No match Movie (poster) - Local art matching: "
                "no candidates returned by enabled artwork providers"
            ),
        ),
        (
            ArtMatchResponse(
                reason="no local file, media-server image or saved URL to compare"
            ),
            10,
            (
                "No match Movie (poster) - Local art matching: no local file, "
                "media-server image or saved URL to compare"
            ),
        ),
        (
            ArtMatchResponse(errors=["Could not read media-server artwork selection"]),
            10,
            (
                "Error Movie (poster) - Local art matching: "
                "Could not read media-server artwork selection"
            ),
        ),
    ],
)
async def test_assets_art_states_why_local_matching_produced_nothing(
    monkeypatch: pytest.MonkeyPatch,
    match_result: ArtMatchResponse,
    threshold: int,
    expected: str,
    *,
    app_config: Settings,
    database: Database,
) -> None:
    item = movie_item()
    matcher = art_matcher(app_config=app_config, database=database)

    async def fake_match(**_kwargs: object) -> ArtMatchOutcome:
        return ArtMatchOutcome(match_result)

    use_art_work(monkeypatch, ArtRunWork([(item, ArtType.POSTER, None)]))
    monkeypatch.setattr(matcher, "match_item_art", fake_match)
    bind_stamper(monkeypatch)

    context = Context(database)
    await asset_run.run_art(
        as_job_context(context),
        ArtRunRequest(
            source_order=[CURRENT_SELECTION, ArtRunSource.LOCAL_ART_MATCHING],
            threshold=threshold,
        ),
        **make_run_downloads(app_config=app_config, database=database),
        art_matcher=matcher,
        art=unused(CollectionArtService),
        candidates=quiet_candidates(app_config=app_config, database=database),
        local_assets=make_local_assets(app_config=app_config, database=database),
        app_config=app_config,
        database=database,
    )

    assert progress_logs(context) == [expected]


async def test_assets_art_says_a_recently_checked_target_was_skipped(
    monkeypatch: pytest.MonkeyPatch,
    db_session: AsyncSession,
    *,
    app_config: Settings,
    database: Database,
) -> None:
    """Recently checked slots are decided while planning, in one line."""

    async def unexpected(*_args: object, **_kwargs: object) -> Never:
        raise AssertionError("recently checked targets are never read or matched")

    db_session.add(movie_item(last_matched_at=utc_now()))
    await db_session.commit()
    local_assets = make_local_assets(app_config=app_config, database=database)
    monkeypatch.setattr(local_assets, "reconcile", unexpected)
    monkeypatch.setattr(ArtSources, "_match_title", unexpected)
    bind_stamper(monkeypatch)

    context = Context(database)
    await asset_run.run_art(
        as_job_context(context),
        ArtRunRequest(skip_recent_val=1, skip_recent_unit=RecentUnit.DAYS),
        **make_run_downloads(app_config=app_config, database=database),
        art_matcher=art_matcher(app_config=app_config, database=database),
        art=unused(CollectionArtService),
        candidates=quiet_candidates(app_config=app_config, database=database),
        local_assets=local_assets,
        app_config=app_config,
        database=database,
    )

    assert progress_logs(context) == [
        "Skipped 2 assets - checked within the last 1 day"
    ]


async def test_assets_art_single_target_without_catalog_art_has_singular_plurality(
    db_session: AsyncSession, *, app_config: Settings, database: Database
) -> None:
    db_session.add(
        MediaItem(
            id=1, title="Movie", media_type=MediaType.MOVIE, folder_path="/media/Movie"
        )
    )
    await enable_catalog(db_session)

    context = Context(database)
    await asset_run.run_art(
        as_job_context(context),
        ArtRunRequest(
            source_order=[CURRENT_SELECTION, ArtRunSource.OVERTUREDB],
            art_types=[ArtType.POSTER],
        ),
        **make_run_downloads(app_config=app_config, database=database),
        art_matcher=art_matcher(app_config=app_config, database=database),
        art=unused(CollectionArtService),
        candidates=quiet_candidates(app_config=app_config, database=database),
        local_assets=make_local_assets(app_config=app_config, database=database),
        app_config=app_config,
        database=database,
    )

    assert progress_logs(context) == ["No match 1 asset - OvertureDB has no entry"]


@pytest.mark.parametrize(
    ("reference", "reason"),
    [
        ("local_file", "replaces the local file"),
        ("media_server", "compared with the media server's image"),
        ("saved_url", "compared with the saved URL's image"),
        (None, "d=3 from TMDB"),
    ],
)
async def test_local_match_queues_best_candidate_and_reports_incomplete_comparison(
    reference: MatchReference | None,
    reason: str,
    monkeypatch: pytest.MonkeyPatch,
    app_config: Settings,
    database: Database,
) -> None:
    item = movie_item()
    matcher = art_matcher(app_config=app_config, database=database)
    response = ArtMatchResponse(
        matches=[
            ArtCandidate(
                url="https://images.test/best.jpg",
                source="TMDB",
                hamming=3,
                width=1000,
                height=1500,
            ),
            ArtCandidate(url="https://images.test/second.jpg", hamming=5),
        ],
        total_compared=2,
        failed=1,
        reference=reference,
    )
    monkeypatch.setattr(
        matcher, "match_item_art", AsyncMock(return_value=ArtMatchOutcome(response))
    )
    queue = AsyncMock(return_value=True)
    monkeypatch.setattr(asset_run, "queue_download", queue)
    use_art_work(monkeypatch, ArtRunWork([(item, ArtType.POSTER, None)]))
    stamper = bind_stamper(monkeypatch)
    context = Context(database)

    await asset_run.run_art(
        as_job_context(context),
        ArtRunRequest(
            source_order=[CURRENT_SELECTION, ArtRunSource.LOCAL_ART_MATCHING],
            threshold=10,
        ),
        **make_run_downloads(app_config=app_config, database=database),
        art_matcher=matcher,
        art=unused(CollectionArtService),
        candidates=quiet_candidates(app_config=app_config, database=database),
        local_assets=make_local_assets(app_config=app_config, database=database),
        app_config=app_config,
        database=database,
    )

    assert queue.await_count == 1
    assert queue.call_args.args[0] == JobTarget.art(
        1, ArtType.POSTER, "https://images.test/best.jpg"
    )
    assert stamper.checked == [1]
    logs = progress_logs(context)
    assert len(logs) == 1
    assert logs[0].startswith("Queued Movie (poster) - ")
    assert reason in logs[0]
    assert "incomplete comparison: could not compare 1 artwork candidates" in logs[0]
    assert context.events[-1][1]["log_targets"].get("Queued", 0) == 1


@pytest.mark.parametrize("adopted", [False, True])
async def test_perfect_match_adoption_rechecks_the_file_before_saving_selection(
    adopted: bool,
    monkeypatch: pytest.MonkeyPatch,
    app_config: Settings,
    database: Database,
) -> None:
    item = movie_item()
    matcher = art_matcher(app_config=app_config, database=database)
    local = FileFacts(
        file_hash="hash",
        file_mtime_ns=100,
        file_size=50,
        fingerprint=None,
        width=1000,
        height=1500,
    )
    response = ArtMatchResponse(
        matches=[
            ArtCandidate(
                url="https://images.test/perfect.jpg", source="TMDB", perfect_match=True
            )
        ],
        total_compared=1,
    )
    match = AsyncMock(return_value=ArtMatchOutcome(response, local))
    monkeypatch.setattr(matcher, "match_item_art", match)
    adopt = AsyncMock(return_value=adopted)
    emit = AsyncMock()
    queue = AsyncMock()
    monkeypatch.setattr(asset_sources, "adopt_art", adopt)
    monkeypatch.setattr(asset_run, "emit_library_item_upserted", emit)
    monkeypatch.setattr(asset_run, "queue_download", queue)
    use_art_work(monkeypatch, ArtRunWork([(item, ArtType.POSTER, None)]))
    stamper = bind_stamper(monkeypatch)
    context = Context(database)

    await asset_run.run_art(
        as_job_context(context),
        ArtRunRequest(
            source_order=[CURRENT_SELECTION, ArtRunSource.LOCAL_ART_MATCHING],
            threshold=-1,
        ),
        **make_run_downloads(app_config=app_config, database=database),
        art_matcher=matcher,
        art=unused(CollectionArtService),
        candidates=quiet_candidates(app_config=app_config, database=database),
        local_assets=make_local_assets(app_config=app_config, database=database),
        app_config=app_config,
        database=database,
    )

    # A preview can sit a step away from the original it is identical to.
    assert match.call_args.kwargs["threshold"] == PERFECT_MATCH_MAX_DISTANCE
    adopt.assert_awaited_once()
    assert adopt.call_args.kwargs["verified"] == local
    assert adopt.call_args.kwargs["url"] == "https://images.test/perfect.jpg"
    queue.assert_not_awaited()
    assert emit.await_count == int(adopted)
    assert stamper.checked == ([1] if adopted else [])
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
    monkeypatch: pytest.MonkeyPatch,
    app_config: Settings,
    database: Database,
) -> None:
    item = movie_item(
        art={"poster": {"file_hash": "hash", "file_mtime_ns": 100, "file_size": 50}}
    )
    matcher = art_matcher(app_config=app_config, database=database)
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
    stamper = bind_stamper(monkeypatch)
    context = Context(database)

    await asset_run.run_art(
        as_job_context(context),
        ArtRunRequest(source_order=[CURRENT_SELECTION, ArtRunSource.OVERTUREDB]),
        **make_run_downloads(app_config=app_config, database=database),
        art_matcher=matcher,
        art=unused(CollectionArtService),
        candidates=quiet_candidates(app_config=app_config, database=database),
        local_assets=make_local_assets(app_config=app_config, database=database),
        app_config=app_config,
        database=database,
    )

    assert progress_logs(context) == [
        "Error Movie (poster) - OvertureDB: invalid image"
    ]
    assert stamper.checked == []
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
    threshold: int,
    log: str,
    monkeypatch: pytest.MonkeyPatch,
    app_config: Settings,
    database: Database,
) -> None:
    """The same picture in another file is taken within the run's threshold."""
    item = movie_item(
        art={"poster": {"file_hash": "hash", "file_mtime_ns": 100, "file_size": 50}}
    )
    matcher = art_matcher(app_config=app_config, database=database)
    monkeypatch.setattr(
        matcher,
        "compare",
        AsyncMock(return_value=ImageComparison(distance=0, identical=False)),
    )
    monkeypatch.setattr(asset_run, "queue_download", AsyncMock(return_value=True))
    use_art_work(
        monkeypatch,
        ArtRunWork(
            [(item, ArtType.POSTER, None)],
            public_index(1, poster_url="https://images.test/poster.jpg"),
        ),
    )
    bind_stamper(monkeypatch)
    context = Context(database)

    await asset_run.run_art(
        as_job_context(context),
        ArtRunRequest(
            source_order=[CURRENT_SELECTION, ArtRunSource.OVERTUREDB],
            threshold=threshold,
        ),
        **make_run_downloads(app_config=app_config, database=database),
        art_matcher=matcher,
        art=unused(CollectionArtService),
        candidates=quiet_candidates(app_config=app_config, database=database),
        local_assets=make_local_assets(app_config=app_config, database=database),
        app_config=app_config,
        database=database,
    )

    assert progress_logs(context)[0].startswith(log)


@pytest.mark.parametrize("failure_point", ["decision", "stamp"])
async def test_slot_failure_does_not_abort_later_targets(
    failure_point: str,
    monkeypatch: pytest.MonkeyPatch,
    app_config: Settings,
    database: Database,
) -> None:
    items = [movie_item(id=1, title="First"), movie_item(id=2, title="Second")]
    matcher = art_matcher(app_config=app_config, database=database)
    index = public_index(1)
    use_art_work(
        monkeypatch,
        ArtRunWork([(item, ArtType.POSTER, None) for item in items], index),
    )
    stamper = bind_stamper(monkeypatch)
    flush = AsyncMock()
    monkeypatch.setattr(stamper, "flush", flush)
    if failure_point == "stamp":
        monkeypatch.setattr(
            stamper, "add", AsyncMock(side_effect=[OSError("disk unavailable"), None])
        )
    else:
        monkeypatch.setattr(
            type(index), "art_url", Mock(side_effect=[ValueError("invalid slot"), None])
        )
    context = Context(database)

    await asset_run.run_art(
        as_job_context(context),
        ArtRunRequest(source_order=[CURRENT_SELECTION, ArtRunSource.OVERTUREDB]),
        **make_run_downloads(app_config=app_config, database=database),
        art_matcher=matcher,
        art=unused(CollectionArtService),
        candidates=quiet_candidates(app_config=app_config, database=database),
        local_assets=make_local_assets(app_config=app_config, database=database),
        app_config=app_config,
        database=database,
    )

    logs = progress_logs(context)
    assert any(line.startswith("Error First (poster)") for line in logs)
    assert logs[-1] == "No match Second (poster) - OvertureDB has no entry"
    flush.assert_awaited_once()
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
    monkeypatch: pytest.MonkeyPatch, app_config: Settings, database: Database
) -> None:
    """Without the failed source's answer, the target is tried on the next run."""
    item = movie_item(
        art={"poster": {"file_hash": "hash", "file_mtime_ns": 100, "file_size": 50}}
    )
    matcher = art_matcher(app_config=app_config, database=database)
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
    stamper = bind_stamper(monkeypatch)
    context = Context(database)

    await asset_run.run_art(
        as_job_context(context),
        ArtRunRequest(
            source_order=[
                CURRENT_SELECTION,
                ArtRunSource.OVERTUREDB,
                ArtRunSource.LOCAL_ART_MATCHING,
            ],
            threshold=PERFECT_MATCH_ONLY,
        ),
        **make_run_downloads(app_config=app_config, database=database),
        art_matcher=matcher,
        art=unused(CollectionArtService),
        candidates=quiet_candidates(app_config=app_config, database=database),
        local_assets=make_local_assets(app_config=app_config, database=database),
        app_config=app_config,
        database=database,
    )

    [log] = progress_logs(context)
    assert log.startswith("Error Movie (poster) - ")
    assert "Local art matching: unavailable" in log
    assert stamper.checked == []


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
    monkeypatch: pytest.MonkeyPatch, *, app_config: Settings, database: Database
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
    await asset_run.run_art(
        as_job_context(context),
        ArtRunRequest(
            art_types=[ArtType.SEASON_POSTER],
            source_order=[CURRENT_SELECTION, ArtRunSource.LOCAL_ART_MATCHING],
        ),
        **make_run_downloads(app_config=app_config, database=database),
        art_matcher=art_matcher(app_config=app_config, database=database),
        art=unused(CollectionArtService),
        candidates=quiet_candidates(app_config=app_config, database=database),
        local_assets=make_local_assets(app_config=app_config, database=database),
        app_config=app_config,
        database=database,
    )

    assert any(LEFT_LIBRARY in line for line in progress_logs(context))


async def test_art_whose_slot_changed_meanwhile_is_left_unchecked(
    monkeypatch: pytest.MonkeyPatch, *, app_config: Settings, database: Database
) -> None:
    async def declined(*_args: object, **_kwargs: object) -> bool:
        raise SelectionChangedError("The slot changed")

    use_art_work(
        monkeypatch,
        ArtRunWork(
            [(movie_item(), ArtType.POSTER, None)],
            public_index(1, poster_url="https://db.example/poster.jpg"),
        ),
    )
    monkeypatch.setattr(asset_run, "queue_download", declined)
    stamper = bind_stamper(monkeypatch)
    context = Context(database)

    await asset_run.run_art(
        as_job_context(context),
        ArtRunRequest(source_order=[CURRENT_SELECTION, ArtRunSource.OVERTUREDB]),
        **make_run_downloads(app_config=app_config, database=database),
        art_matcher=art_matcher(app_config=app_config, database=database),
        art=unused(CollectionArtService),
        candidates=quiet_candidates(app_config=app_config, database=database),
        local_assets=make_local_assets(app_config=app_config, database=database),
        app_config=app_config,
        database=database,
    )

    assert "the selection changed during the run" in progress_logs(context)[0]
    assert stamper.checked == []
