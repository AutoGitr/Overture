"""Assets restores a saved selection whose file was deleted or replaced outside it."""

lazy from pathlib import Path
lazy from typing import Any

lazy import pytest
lazy from sqlmodel.ext.asyncio.session import AsyncSession

lazy from overture.config import Settings
lazy from overture.db.ledger import select_art
lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.session import Database
lazy from overture.domain import (
    CURRENT_SELECTION,
    ArtRunSource,
    ArtType,
    MediaType,
    ServerAsset,
    ThemeRunSource,
)
lazy from overture.schemas.asset_runs import ArtRunRequest, ThemeRunRequest
lazy from overture.services.asset_runs.plan import SAVED_SELECTION
lazy from overture.services.local_assets.service import LocalAssets
lazy from overture.services.storage.assets import AssetStorage
lazy from overture.utils.art_urls import PublicArtUrl
lazy from overture.utils.hashing import compute_bytes_hash
lazy from tests.helpers.asset_run_helpers import (
    Context,
    fast_fingerprints,
    make_asset_runs,
    no_tags,
    progress_logs,
    record_downloads,
)
lazy from tests.helpers.factories import seed_asset, seed_theme
lazy from tests.helpers.media_servers import served_item
lazy from tests.helpers.runtime_helpers import (
    make_local_assets,
)

SAVED_URL = PublicArtUrl("https://saved.test/poster.jpg")
WRITTEN = b"the saved poster as Overture wrote it"
REPLACED = b"a poster another program wrote"

#: What each file on disk is, against the one Overture recorded for the selection.
CASES = ("unchanged", "replaced", "replaced since the last refresh", "deleted")


def _seed(
    session: AsyncSession, folder: Path, file_name: str, case: str
) -> tuple[MediaItem, dict[str, Any]]:
    """Add a movie whose file Overture wrote, changed as *case* says.

    Returns:
        The movie, and the file facts the last refresh recorded for it.
    """
    folder.mkdir()
    path = folder / file_name
    data = REPLACED if case == "replaced" else WRITTEN
    path.write_bytes(data)
    recorded = {
        "file_hash": compute_bytes_hash(data),
        "file_mtime_ns": path.stat().st_mtime_ns,
        "file_size": len(data),
    }
    if case == "replaced since the last refresh":
        path.write_bytes(REPLACED + b" again")
    elif case == "deleted":
        path.unlink()
    item = served_item(
        id=1, title="Movie", media_type=MediaType.MOVIE, folder_path=str(folder)
    )
    session.add(item)
    return item, recorded


def _local_assets(
    monkeypatch: pytest.MonkeyPatch, *, app_config: Settings, database: Database
) -> LocalAssets:
    monkeypatch.setattr(
        "overture.services.local_assets.theme.ffprobe_theme_metadata", no_tags
    )
    return make_local_assets(
        app_config=app_config,
        database=database,
        asset_storage=AssetStorage(app_config=app_config),
        image_workers=fast_fingerprints(monkeypatch, app_config=app_config),
    )


def _expected_lines(case: str, target: str) -> list[str]:
    """The same lines for art and themes, as one rule decides both."""
    if case == "unchanged":
        return [f"Skipped 1 asset - {SAVED_SELECTION}"]
    how = "missing" if case == "deleted" else "replaced outside Overture"
    return [
        f"Queued {target} - restores the saved selection; local file {how}",
        f"Downloaded {target} - written to disk",
    ]


@pytest.mark.parametrize("case", CASES)
async def test_a_saved_poster_is_restored_unless_its_file_is_the_one_overture_wrote(
    case: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    db_session: AsyncSession,
    *,
    app_config: Settings,
    database: Database,
) -> None:
    item, recorded = _seed(db_session, tmp_path / "Movie", "poster.jpg", case)
    select_art(item, ServerAsset.POSTER, SAVED_URL)
    seed_asset(
        item, ArtType.POSTER, content_hash=compute_bytes_hash(WRITTEN), **recorded
    )
    await db_session.commit()
    queued = record_downloads(monkeypatch)

    context = Context(database)
    await context.run(
        make_asset_runs(
            local_assets=_local_assets(
                monkeypatch, app_config=app_config, database=database
            ),
            app_config=app_config,
            database=database,
        ).run,
        ArtRunRequest(
            source_order=[CURRENT_SELECTION, ArtRunSource.LOCAL_ART_MATCHING],
            art_types=[ArtType.POSTER],
        ),
    )

    assert [target.source for target in queued] == (
        [] if case == "unchanged" else [SAVED_URL]
    )
    assert progress_logs(context) == _expected_lines(case, "Movie (poster)")


@pytest.mark.parametrize("case", CASES)
async def test_a_saved_theme_is_restored_unless_its_file_is_the_one_overture_wrote(
    case: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    db_session: AsyncSession,
    *,
    app_config: Settings,
    database: Database,
) -> None:
    item, recorded = _seed(db_session, tmp_path / "Movie", "theme.mp3", case)
    seed_theme(
        item,
        "savedVideo1",
        content_hash=compute_bytes_hash(WRITTEN),
        file_duration=30,
        **recorded,
    )
    await db_session.commit()
    queued = record_downloads(monkeypatch)

    context = Context(database)
    await context.run(
        make_asset_runs(
            app_config=app_config,
            local_assets=_local_assets(
                monkeypatch, app_config=app_config, database=database
            ),
            database=database,
        ).run,
        ThemeRunRequest(
            source_order=[CURRENT_SELECTION, ThemeRunSource.YOUTUBE_SEARCH]
        ),
    )

    assert [target.source for target in queued] == (
        [] if case == "unchanged" else ["savedVideo1"]
    )
    assert progress_logs(context) == _expected_lines(case, "Movie (theme)")
