"""Work on a title's or a collection's assets waits for other work on them."""

lazy from collections.abc import Callable, Coroutine
lazy from pathlib import Path
lazy from typing import Any, override

lazy import pytest

lazy from overture.config import Settings
lazy from overture.db.ledger import FileFacts, Selection
lazy from overture.db.session import Database
lazy from overture.domain import (
    ArtType,
    CollectionPosterStyle,
    IncrementalThemeOrder,
    MediaType,
    ServerAsset,
)
lazy from overture.runtime import RuntimeServices
lazy from overture.schemas.art import SaveArtRequest
lazy from overture.schemas.removal import AssetRemoval
lazy from overture.services.art.selection import adopt_art
lazy from overture.services.asset_runs.support import queue_download
lazy from overture.services.collection_policy.locks import (
    COLLECTIONS_LOCK,
    collection_lock,
)
lazy from overture.services.downloads.catalog import (
    queue_overturedb_downloads_for_items,
)
lazy from overture.services.downloads.queue import JobTarget
lazy from overture.services.downloads.targets import Target
lazy from overture.services.items.library import require_item
lazy from overture.services.local_assets.service import LocalAssets
lazy from overture.services.storage.content import Content
lazy from overture.utils.art_urls import PublicArtUrl
lazy from tests.helpers.asset_run_helpers import make_asset_runs
lazy from tests.helpers.collection_helpers import managing_rule, stored_collection
lazy from tests.helpers.factories import seed_asset, seed_theme, theme_audio
lazy from tests.helpers.media_servers import served_item
lazy from tests.helpers.publishers import NullEventPublisher
lazy from tests.helpers.runtime_helpers import (
    NoopYoutube,
    make_local_assets,
    make_runtime,
)
lazy from tests.helpers.waits import waits_for

URL = PublicArtUrl("https://image.tmdb.org/t/p/original/poster.jpg")
VIDEO = "abcDEF123_4"

type Work = Callable[[RuntimeServices], Coroutine[Any, Any, object]]


class Themes(NoopYoutube):
    """Stands in for yt-dlp, which answers every video with the same audio."""

    @override
    async def download_audio(
        self, *_args: object, **_options: object
    ) -> tuple[Content, str | None]:
        return theme_audio(), "Theme"


@pytest.fixture
async def runtime(
    tmp_path: Path, app_config: Settings, database: Database
) -> RuntimeServices:
    """The assembled services, with title 1 and collection 1 stored."""
    folder = tmp_path / "Movie"
    folder.mkdir()
    title = served_item(
        id=1, media_type=MediaType.MOVIE, title="Movie", folder_path=str(folder)
    )
    saga = seed_theme(stored_collection(id=1, title="Saga"), VIDEO)
    seed_asset(saga, ServerAsset.POSTER, upload_hash="kept", file_hash="kept")
    async with database.write_session() as session:
        session.add_all([title, saga])
        await session.flush()
        session.add(managing_rule(1))
    return make_runtime(
        app_config=app_config, database=database, config_dir=tmp_path, youtube=Themes()
    )


def _local_assets(runtime: RuntimeServices) -> LocalAssets:
    return make_local_assets(
        app_config=runtime.app_settings,
        database=runtime.database,
        asset_storage=runtime.asset_storage,
    )


async def _download(runtime: RuntimeServices) -> None:
    target = JobTarget(ServerAsset.THEME, VIDEO, media_item_id=1)
    async with runtime.database.write_session() as session:
        queued = runtime.downloads.queue_job(session, target, "Movie")
    await runtime.download_runner.run(queued.download)


async def _queue_for_a_run(runtime: RuntimeServices) -> None:
    async with runtime.database.read_session() as session:
        item = await require_item(session, 1)
    target = Target(item, ServerAsset.THEME)
    await queue_download(
        target,
        target.download(VIDEO),
        downloads=runtime.downloads,
        asset_locks=runtime.asset_storage.asset_locks,
        database=runtime.database,
    )


async def _refresh_theme_folder(runtime: RuntimeServices) -> None:
    runs = make_asset_runs(
        app_config=runtime.app_settings,
        database=runtime.database,
        asset_locks=runtime.asset_storage.asset_locks,
    )
    await runs.refresh_theme_folder(stored_collection(id=1), NullEventPublisher())


#: What works on title 1, each holding its lock.
TITLE_WORK: dict[str, Work] = {
    "art chosen": lambda runtime: runtime.art.save(
        1, ArtType.POSTER, SaveArtRequest(url=URL, width=1000, height=1500)
    ),
    "art removed": lambda runtime: runtime.art.remove(1, "art", AssetRemoval()),
    "art adopted": lambda runtime: adopt_art(
        1,
        ArtType.POSTER,
        season_id=None,
        url=URL,
        verified=FileFacts("matched", 1, 1),
        planned=None,
        asset_storage=runtime.asset_storage,
        database=runtime.database,
    ),
    "theme chosen": lambda runtime: runtime.themes.select(1, VIDEO),
    "theme removed": lambda runtime: runtime.themes.remove(1, AssetRemoval()),
    "download stored": _download,
    "download queued by a run": _queue_for_a_run,
    "download queued by the catalog": lambda runtime: (
        queue_overturedb_downloads_for_items(
            [1],
            include_art=True,
            theme_order=IncrementalThemeOrder.OFF,
            downloads=runtime.downloads,
            asset_locks=runtime.asset_storage.asset_locks,
            database=runtime.database,
        )
    ),
    "files read": lambda runtime: _local_assets(runtime).refresh_locked(
        1, kinds=[ServerAsset.THEME]
    ),
    "files of a page read": lambda runtime: _local_assets(runtime).reconcile(
        item_ids=[1]
    ),
}

#: What works on collection 1, each holding its lock.
COLLECTION_WORK: dict[str, Work] = {
    "art removed": lambda runtime: runtime.collection_art.remove(
        1, ArtType.POSTER, AssetRemoval()
    ),
    "art adopted": lambda runtime: runtime.collection_art.adopt(
        1,
        ArtType.POSTER,
        URL,
        CollectionPosterStyle.INDIVIDUAL,
        planned=Selection(upload_hash="kept"),
    ),
    "theme files read": _refresh_theme_folder,
}


@pytest.mark.parametrize("work", TITLE_WORK.values(), ids=TITLE_WORK)
async def test_work_on_a_title_waits_for_other_work_on_it(
    runtime: RuntimeServices, work: Work
) -> None:
    await waits_for(runtime.asset_storage.asset_locks, 1, work(runtime))


@pytest.mark.parametrize("work", COLLECTION_WORK.values(), ids=COLLECTION_WORK)
async def test_work_on_a_collection_waits_for_other_work_on_it(
    runtime: RuntimeServices, work: Work
) -> None:
    await waits_for(
        runtime.asset_storage.asset_locks, collection_lock(1), work(runtime)
    )


async def test_changing_a_collections_art_waits_for_what_reads_every_collection(
    runtime: RuntimeServices,
) -> None:
    await waits_for(
        runtime.asset_storage.asset_locks,
        COLLECTIONS_LOCK,
        COLLECTION_WORK["art removed"](runtime),
    )
