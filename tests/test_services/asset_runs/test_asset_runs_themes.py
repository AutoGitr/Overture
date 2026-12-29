"""Source decisions and outcomes of Assets theme runs."""

lazy import asyncio
lazy from pathlib import Path
lazy from typing import Any, Never, cast

lazy import pytest

lazy from overture.config import Settings
lazy from overture.db.session import Database
lazy from overture.domain import (
    CURRENT_SELECTION,
    MediaType,
    ServerAsset,
    ThemeRunSource,
)
lazy from overture.schemas.asset_runs import (
    ThemeRunRequest,
)
lazy from overture.schemas.themes import ThemeSearchResult
lazy from overture.services.asset_runs import run as asset_run
lazy from overture.services.asset_runs.run import AssetRuns
lazy from overture.services.downloads.queue import JobTarget
lazy from tests.helpers.asset_run_helpers import (
    Context,
    ThemeRunWork,
    make_asset_runs,
    movie_item,
    progress_logs,
    record_checked,
    record_downloads,
    use_theme_work,
)
lazy from tests.helpers.factories import seed_theme
lazy from tests.helpers.media_servers import served_item


async def test_assets_themes_source_order_falls_back_to_youtube_search(
    monkeypatch: pytest.MonkeyPatch, *, app_config: Settings, database: Database
) -> None:
    item = seed_theme(
        served_item(
            id=1,
            media_type=MediaType.MOVIE,
            title="Movie",
            year=1979,
            last_matched_at=None,
        ),
        None,
    )

    async def fake_search(_query: str, *, limit: int) -> list[ThemeSearchResult]:
        assert limit > 1
        # The full score tops the results but is longer than a theme may be.
        return [
            ThemeSearchResult(id="longSCORE12", title="Full Score", duration=4000),
            ThemeSearchResult(id="abcDEF12345", title="Movie Theme", duration=90),
        ]

    use_theme_work(
        monkeypatch, ThemeRunWork([item], "{title} theme", durations=(20, 600))
    )
    queued = record_downloads(monkeypatch)
    checked = record_checked(monkeypatch)

    class FakeYoutubeResolver:
        async def search(self, query: str, limit: int = 10) -> list[ThemeSearchResult]:
            return await fake_search(query, limit=limit)

    context = Context(database)
    await context.run(
        make_asset_runs(
            youtube_resolver=cast("Any", FakeYoutubeResolver()),
            app_config=app_config,
            database=database,
        ).run,
        ThemeRunRequest(
            source_order=[
                CURRENT_SELECTION,
                ThemeRunSource.OVERTUREDB,
                ThemeRunSource.YOUTUBE_SEARCH,
            ]
        ),
    )

    assert queued == [JobTarget(ServerAsset.THEME, "abcDEF12345", media_item_id=1)]
    assert checked == [1]
    assert progress_logs(context) == [
        "Queued Movie (theme) - YouTube search: Movie Theme",
        "Downloaded Movie (theme) - written to disk",
    ]
    completed = context.events[-1][1]
    assert completed["log_targets"].get("Queued", 0) == 1


async def test_assets_themes_queue_failure_does_not_abort_remaining_items(
    runs: AssetRuns,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    database: Database,
) -> None:
    failing = seed_theme(
        served_item(
            id=1,
            media_type=MediaType.MOVIE,
            title="Broken",
            folder_path=str(tmp_path / "Broken"),
        ),
        "abcDEF12345",
    )
    complete = seed_theme(
        served_item(
            id=2,
            media_type=MediaType.MOVIE,
            title="Complete",
        ),
        file_hash="theme-hash",
    )

    complete.folder_path = str(tmp_path)
    (tmp_path / "theme.mp3").write_bytes(b"existing asset")

    async def fail_queue(*_args: object, **_kwargs: object) -> Never:
        raise OSError("storage unavailable")

    use_theme_work(monkeypatch, ThemeRunWork([failing, complete], "{title} theme"))
    monkeypatch.setattr(asset_run, "queue_download", fail_queue)

    context = Context(database)
    await context.run(
        runs.run,
        ThemeRunRequest(),
    )

    assert progress_logs(context) == [
        (
            "Error Broken (theme) - could not queue the download (restores the saved "
            "selection; local file missing): storage unavailable"
        ),
        (
            "Skipped Complete (theme) - kept the theme in place; no source is ranked "
            "above Current selection"
        ),
    ]
    completed = context.events[-1][1]
    assert completed["done"] == 2
    assert completed["log_targets"].get("Error", 0) == 1
    assert completed["log_targets"].get("Skipped", 0) == 1


async def test_theme_searches_overlap_but_items_are_reported_in_plan_order(
    monkeypatch: pytest.MonkeyPatch,
    app_config: Settings,
    database: Database,
) -> None:
    items = [movie_item(id=index, title=f"Movie {index}") for index in range(1, 6)]
    running = 0
    peak = 0

    class SlowSearch:
        async def search(
            self, query: str, **_options: object
        ) -> list[ThemeSearchResult]:
            nonlocal running, peak
            running += 1
            peak = max(peak, running)
            # Earlier items take more event-loop turns, so they finish last.
            for _turn in range(6 - int(query.rsplit(" ", 1)[1])):
                await asyncio.sleep(0)
            running -= 1
            return [ThemeSearchResult(id=f"video-{query}", title=query)]

    context = Context(database)
    use_theme_work(monkeypatch, ThemeRunWork(items, "{title}"))
    record_downloads(monkeypatch)

    await context.run(
        make_asset_runs(
            youtube_resolver=cast("Any", SlowSearch()),
            app_config=app_config,
            database=database,
        ).run,
        ThemeRunRequest(
            source_order=[CURRENT_SELECTION, ThemeRunSource.YOUTUBE_SEARCH]
        ),
    )

    queued = [line for line in progress_logs(context) if line.startswith("Queued")]
    assert [line.split(" - ")[0] for line in queued] == [
        f"Queued Movie {index} (theme)" for index in range(1, 6)
    ]
    assert peak > 1
