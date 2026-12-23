"""Sync engine workflow and scheduler tests."""

lazy import asyncio
lazy import sqlite3
lazy import threading
lazy from collections import Counter
lazy from collections.abc import AsyncIterator, Callable, Sequence
lazy from dataclasses import replace
lazy from datetime import UTC, datetime, timedelta
lazy from pathlib import Path
lazy from typing import Any, override

lazy import pytest
lazy from pydantic import SecretStr
lazy from sqlmodel import select

lazy from overture.config import Settings
lazy from overture.db.ledger import read_asset
lazy from overture.db.models.library import Library
lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.models.media_item_copy import MediaItemCopy
lazy from overture.db.models.media_server import MediaServer
lazy from overture.db.models.saved_schedule import SavedSchedule
lazy from overture.db.models.settings import get_app_settings
lazy from overture.db.session import Database
lazy from overture.domain import (
    AssetStatus,
    AutoUnmonitor,
    IncrementalThemeOrder,
    JobKind,
    JobOutcome,
    MediaServerState,
    MediaType,
    ServerAsset,
    ServerType,
    TermKind,
)
lazy from overture.integrations.tmdb import TMDBClient, TmdbFacts
lazy from overture.jobs import results as job_results
lazy from overture.jobs.gate import LibraryGate
lazy from overture.jobs.progress_log import Report
lazy from overture.jobs.runner import JobContext, ManagedJob, run_managed_job
lazy from overture.jobs.tally import JobTally
lazy from overture.media_servers.adapters import (
    MAX_SEASONS_PER_SHOW,
    ServerCollection,
    ServerItem,
    ServerSeason,
    ServerSection,
    SyncStopCheck,
    image_version,
)
lazy from overture.media_servers.collections import NoCollectionThemes
lazy from overture.media_servers.errors import MediaServerError
lazy from overture.media_servers.health import MediaServerHealthTracker
lazy from overture.media_servers.registry import Provider
lazy from overture.repositories.copies import CopyRepository
lazy from overture.schemas.common import Status
lazy from overture.schemas.job_log import JobLogEntry
lazy from overture.schemas.sync import (
    SyncRunRequest,
    SyncScheduleConfig,
    SyncScheduleWrite,
)
lazy from overture.services.downloads.catalog import QueuedDownloads
lazy from overture.services.image_workers import ImageWorkers
lazy from overture.services.local_assets.service import LocalAssets
lazy from overture.services.schedules.scheduler import SchedulerService
lazy from overture.services.servers.copies import ServerCopies
lazy from overture.services.sync import engine as module
lazy from overture.services.sync import reconciler as reconciler_module
lazy from overture.services.sync import runner as sync_runner_module
lazy from overture.services.sync.collection_sync import CollectionSync
lazy from overture.services.sync.engine import SyncEngine
lazy from overture.services.sync.reconciler import (
    LibraryReconciler,
    ServerTurn,
    SyncResult,
)
lazy from overture.services.sync.runner import CollectionGroupRunner
lazy from overture.services.sync.staging import StagedListing
lazy from overture.services.sync.tmdb_enrichment import TmdbEnrichment
lazy from overture.services.sync.tmdb_seasons import TmdbSeasonSync
lazy from overture.utils.locks import KeyedLock
lazy from tests.helpers.asset_run_helpers import enable_catalog
lazy from tests.helpers.factories import MP3, CatalogItemFactory, theme_file_hash
lazy from tests.helpers.media_servers import (
    TEST_SERVER,
    TEST_SERVER_ID,
    copy_ids,
    served_item,
)
lazy from tests.helpers.publishers import NullEventPublisher
lazy from tests.helpers.runtime_helpers import (
    JobProbe,
    NoopDownloads,
    NoopProviderRegistry,
    NoTmdbFacts,
    RecordingPublisher,
    make_local_assets,
    server_sections,
    unused,
)
lazy from tests.helpers.sync_helpers import (
    NoCollections,
    NoGroups,
    RecordedReport,
    sync_full,
)
lazy from tests.helpers.waits import HANG_GUARD


def normalized_items() -> list[ServerItem]:
    return [
        ServerItem(
            id="server-42",
            title="Forwarded movie",
            year=2026,
            guids={"tmdb": "42"},
            media_type=MediaType.MOVIE,
            poster_url=None,
            background_url=None,
            library_id="1:1",
        )
    ]


class Listing:
    """A fake server's collections: what it lists, and no themes."""

    themes = NoCollectionThemes()
    smart = None

    def __init__(self, server: FakeProvider) -> None:
        self._server = server

    async def list_all(self) -> list[ServerCollection]:
        return await self._server.list_collections()


class FakeProvider:
    server_type = ServerType.PLEX

    def __init__(self) -> None:
        self.items = normalized_items()
        self.calls: list[dict[str, Any]] = []
        #: A fake server keeps no collections unless a test lists some.
        self.collections: Listing | None = None

    async def list_collections(self) -> list[ServerCollection]:
        raise AssertionError("This server keeps no collections")

    async def get_sections(self) -> list[ServerSection]:
        return server_sections(self.items)

    async def iter_items(
        self,
        library_ids: list[str] | None = None,
    ) -> AsyncIterator[list[ServerItem]]:
        self.calls.append({"library_ids": library_ids})
        yield self.items

    async def iter_items_since(
        self,
        _since: datetime,
        _library_ids: list[str] | None = None,
    ) -> AsyncIterator[list[ServerItem]]:
        yield self.items

    async def get_credits(
        self, _server_item_ids: list[str]
    ) -> dict[str, dict[TermKind, tuple[str, ...]]]:
        raise AssertionError("Plex items carry their credits")


async def test_staged_listing_rejects_duplicate_ids_across_pages(
    tmp_path: Path,
) -> None:
    item = normalized_items()[0]
    async with StagedListing(tmp_path / "provider.sqlite") as listing:
        await listing.append([item])
        with pytest.raises(MediaServerError, match="duplicate item IDs"):
            await listing.append([replace(item, id="server-43"), item])
        # The rejected page rolls back whole, not up to its duplicate.
        assert await listing.count() == 1


async def test_staged_listing_rejects_unbounded_show_seasons(tmp_path: Path) -> None:
    show = replace(
        normalized_items()[0],
        media_type=MediaType.SHOW,
        seasons=[ServerSeason(num=1)] * (MAX_SEASONS_PER_SHOW + 1),
    )
    async with StagedListing(tmp_path / "provider.sqlite") as listing:
        with pytest.raises(MediaServerError, match="too many seasons"):
            await listing.append([show])
        assert await listing.count() == 0


async def test_staged_listing_closes_when_cancelled_while_opening(
    tmp_path: Path,
) -> None:
    opened = asyncio.Event()
    release = threading.Event()
    loop = asyncio.get_running_loop()

    class DelayedListing(StagedListing):
        @override
        def _create(self) -> None:
            super()._create()
            loop.call_soon_threadsafe(opened.set)
            release.wait()

    listing = DelayedListing(tmp_path / "provider.sqlite")

    async def stage() -> None:
        async with listing:
            raise AssertionError("Cancelled listing must not be entered")

    task = asyncio.create_task(stage())
    try:
        await asyncio.wait_for(opened.wait(), 2)
        task.cancel()
    finally:
        release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    with pytest.raises(RuntimeError, match="not open"):
        _ = listing.connection


async def test_staged_sync_assigns_shared_guid_items_to_distinct_rows(
    tmp_path: Path,
    *,
    app_config: Settings,
    database: Database,
) -> None:
    async with database.write_session() as session:
        session.add(
            served_item(
                id=1,
                media_type=MediaType.MOVIE,
                title="Movie",
                tmdb_id=42,
                server_item_id="old-server-id",
            )
        )
    first = normalized_items()[0]
    second = replace(first, id="server-43")
    reconciler = LibraryReconciler(
        publisher=NullEventPublisher(),
        local_assets=make_local_assets(app_config=app_config, database=database),
        downloads=NoopDownloads(),
        app_config=app_config,
        database=database,
    )
    async with StagedListing(tmp_path / "provider.sqlite") as listing:
        await listing.append([first, second])
        report = RecordedReport()
        await reconciler.sync_staged(
            listing,
            ServerTurn(TEST_SERVER_ID),
            library_ids=None,
            report=report,
            stop_check=None,
        )
        assert (report[JobOutcome.ERROR], report.done) == (0, 2)
        assert await listing.is_mapped(1)
        assert await listing.is_mapped(2)


async def test_a_fix_match_on_the_lead_server_rematches_the_title(
    *, app_config: Settings, database: Database
) -> None:
    async with database.write_session() as session:
        session.add(
            served_item(
                id=1,
                media_type=MediaType.MOVIE,
                title="Movie",
                tmdb_id=111,
                imdb_id="tt111",
                tmdb_checked_id=111,
                original_language="fr",
                folder_path="/movies/Movie",
                server_item_id="server-42",
            )
        )
    rematched = replace(
        normalized_items()[0], guids={"tmdb": "222"}, folder_path="/movies/Movie"
    )
    reconciler = LibraryReconciler(
        publisher=NullEventPublisher(),
        local_assets=make_local_assets(app_config=app_config, database=database),
        downloads=NoopDownloads(),
        app_config=app_config,
        database=database,
    )

    await sync_full(reconciler, [rematched])

    async with database.read_session() as session:
        [item] = (await session.exec(select(MediaItem))).all()
    # The old match's IMDb ID and TMDB facts go; TMDB refills them.
    assert (item.tmdb_id, item.imdb_id) == (222, None)
    assert (item.tmdb_checked_id, item.original_language) == (None, None)


async def test_one_sync_completes_and_unmonitors_a_title_overturedb_has_no_theme_for(
    *,
    app_config: Settings,
    database: Database,
    catalog_item_factory: CatalogItemFactory,
) -> None:
    async with database.write_session() as session:
        await enable_catalog(session)
        settings = await get_app_settings(session)
        settings.auto_unmonitor = AutoUnmonitor.THEME
        session.add(settings)
        session.add(catalog_item_factory(tmdb_id=42, no_theme=True))
    reconciler = LibraryReconciler(
        publisher=NullEventPublisher(),
        local_assets=make_local_assets(app_config=app_config, database=database),
        downloads=NoopDownloads(),
        app_config=app_config,
        database=database,
    )

    await sync_full(reconciler, normalized_items())

    async with database.read_session() as session:
        item = (await session.exec(select(MediaItem))).one()
    theme = read_asset(item, ServerAsset.THEME)
    assert (theme.needed, theme.status) == (False, AssetStatus.COMPLETE)
    assert item.monitored is False


@pytest.mark.parametrize("method", ["sync_full", "sync_recent"])
async def test_listed_sync_skips_rows_it_already_claimed(
    method: str,
    *,
    app_config: Settings,
    database: Database,
) -> None:
    async with database.write_session() as session:
        session.add(
            served_item(
                id=1,
                media_type=MediaType.MOVIE,
                title="Movie",
                tmdb_id=42,
                server_item_id="old-server-id",
            )
        )
    first = normalized_items()[0]
    second = replace(first, id="server-43")
    reconciler = LibraryReconciler(
        publisher=NullEventPublisher(),
        local_assets=make_local_assets(app_config=app_config, database=database),
        downloads=NoopDownloads(),
        app_config=app_config,
        database=database,
    )

    items = [first, second]
    report = RecordedReport()
    if method == "sync_full":
        await sync_full(reconciler, items, report=report)
    else:
        await reconciler.sync_recent(items, ServerTurn(TEST_SERVER_ID), report=report)

    assert (report[JobOutcome.ERROR], report.done) == (0, 2)
    async with database.read_session() as session:
        ids = await copy_ids(session)
    assert sorted(ids.items()) == [
        (1, "server-42"),
        (2, "server-43"),
    ]


async def test_sync_records_the_versions_of_the_images_each_copy_shows(
    *,
    app_config: Settings,
    database: Database,
) -> None:
    poster = "https://jellyfin.test/Items/server-42/Images/Primary?tag=a"
    item = replace(normalized_items()[0], poster_url=poster, background_url=None)
    reconciler = LibraryReconciler(
        publisher=NullEventPublisher(),
        local_assets=make_local_assets(app_config=app_config, database=database),
        downloads=NoopDownloads(),
        app_config=app_config,
        database=database,
    )

    await sync_full(reconciler, [item], report=RecordedReport())

    async with database.read_session() as session:
        (copy,) = (await session.exec(select(MediaItemCopy))).all()
    # Named by a version, never the server's link; none where it shows none.
    assert (copy.poster_version, copy.background_version) == (
        image_version(poster),
        None,
    )


async def test_staged_sync_stamps_items_and_reports_changes_stamped(
    tmp_path: Path,
    *,
    app_config: Settings,
    database: Database,
) -> None:
    unchanged = normalized_items()[0]
    changed = replace(unchanged, id="server-43", title="New title", guids={})
    async with database.write_session() as session:
        session.add_all(
            [
                served_item(
                    id=1,
                    media_type=MediaType.MOVIE,
                    title=unchanged.title,
                    year=unchanged.year,
                    tmdb_id=42,
                    server_item_id=unchanged.id,
                    library_id=unchanged.library_id,
                ),
                served_item(
                    id=2,
                    media_type=MediaType.MOVIE,
                    title="Old title",
                    year=changed.year,
                    server_item_id=changed.id,
                    library_id=changed.library_id,
                ),
            ]
        )
    publisher = RecordingPublisher()
    reconciler = LibraryReconciler(
        publisher=publisher,
        local_assets=make_local_assets(app_config=app_config, database=database),
        downloads=NoopDownloads(),
        app_config=app_config,
        database=database,
    )
    async with StagedListing(tmp_path / "provider.sqlite") as listing:
        await listing.append([unchanged, changed])
        report = RecordedReport()
        await reconciler.sync_staged(
            listing,
            ServerTurn(TEST_SERVER_ID),
            library_ids=None,
            report=report,
            stop_check=None,
        )

    assert (report[JobOutcome.UNCHANGED], report[JobOutcome.UPDATED]) == (1, 1)
    async with database.read_session() as session:
        items = (await session.exec(select(MediaItem))).all()
        copies = (await session.exec(select(MediaItemCopy))).all()
    assert all(item.last_synced_at for item in items)
    assert all(copy.verified_at for copy in copies)
    # The changed item's event already carries the stamp its art URLs use.
    [upserted] = [
        payload
        for event, payload in publisher.events
        if event == "library.item.upserted"
    ]
    assert upserted["item"]["id"] == 2
    assert upserted["item"]["last_synced_at"] is not None


async def test_partial_provider_listing_cannot_reconcile(
    tmp_path: Path, database: Database
) -> None:
    class PartialProvider(FakeProvider):
        @override
        async def iter_items(
            self, library_ids: list[str] | None = None
        ) -> AsyncIterator[list[ServerItem]]:
            yield self.items
            raise OSError("second page failed")

    class Reconciler(FakeReconciler):
        @override
        async def sync_staged(self, *_args: Any, **_kwargs: Any) -> SyncResult:
            raise AssertionError("Partial provider listing reached reconciliation")

    probe = JobProbe(JobKind.SYNC, database)
    await sync_runner_module.run_sync(
        probe.context,
        provider_registry=NoopProviderRegistry(PartialProvider()),
        reconciler=Reconciler(),
        config_dir=tmp_path,
        tmdb_seasons=NoTmdbShows(),
        enrichment=NoTmdbFacts(),
        collections=NoCollections(),
        groups=NoGroups(),
    )
    assert probe.names()[-1] == "sync.failed"


class NoTmdbShows(TmdbSeasonSync):
    def __init__(self) -> None:
        pass

    @override
    async def targets(self) -> list[MediaItem]:
        return []


class FakeReconciler(LibraryReconciler):
    def __init__(self) -> None:
        pass

    @override
    async def record_libraries(
        self, server_id: int, sections: Sequence[ServerSection]
    ) -> None:
        """Record nothing; these tests reconcile no database."""

    @override
    async def sync_staged(
        self,
        listing: Any,
        turn: ServerTurn,
        *,
        library_ids: list[str] | None,
        report: Report,
        stop_check: SyncStopCheck | None,
    ) -> SyncResult:
        rows = await listing.batch(0)
        assert [item for _, item in rows] == normalized_items()
        assert library_ids == ["1:1"]
        assert stop_check is not None
        assert stop_check() is False
        await report(JobOutcome.ADDED, "One", "pulled")
        await report(JobOutcome.UNCHANGED, "Two", "checked")
        return SyncResult(created_item_ids=[42])

    @override
    async def sync_recent(
        self,
        server_items: list[ServerItem],
        turn: ServerTurn,
        *,
        report: Report,
        stop_check: SyncStopCheck | None = None,
    ) -> SyncResult:
        raise AssertionError("sync_recent was not expected")


def make_engine(
    provider: FakeProvider | None = None,
    publisher: NullEventPublisher | None = None,
    scheduler: SchedulerService | None = None,
    *,
    app_config: Settings,
    database: Database,
    config_dir: Path,
) -> SyncEngine:
    return SyncEngine(
        tmdb_client=unused(TMDBClient),
        config_dir=config_dir,
        downloads=NoopDownloads(),
        asset_locks=KeyedLock[int | str](),
        provider_registry=NoopProviderRegistry(provider),
        scheduler=scheduler or SchedulerService(app_config=app_config),
        publisher=publisher or NullEventPublisher(),
        library_gate=LibraryGate(),
        local_assets=unused(LocalAssets),
        app_config=app_config,
        database=database,
        groups=NoGroups(),
        server_copies=unused(ServerCopies),
    )


@pytest.mark.parametrize("mode", ["full", "incremental"])
async def test_sync_schedule_waits_for_a_busy_slot(
    tmp_path: Path,
    mode: str,
    monkeypatch: pytest.MonkeyPatch,
    *,
    app_config: Settings,
    database: Database,
) -> None:
    publisher = RecordingPublisher()
    engine = make_engine(
        publisher=publisher,
        app_config=app_config,
        database=database,
        config_dir=tmp_path,
    )
    order: list[str] = []
    release = asyncio.Event()

    async def manual(_context: JobContext) -> None:
        order.append("manual")
        await release.wait()

    async def run_scheduled(_context: JobContext) -> None:
        order.append(mode)

    def full_sync(_config: SyncScheduleConfig) -> Callable[..., Any]:
        return run_scheduled

    async def poll(*_args: object) -> None:
        order.append(mode)

    monkeypatch.setattr(engine, "_full_sync", full_sync)
    monkeypatch.setattr(engine, "_poll_new_media", poll)
    body = SyncScheduleWrite(
        name="Scheduled",
        cron_expression="0 3 * * *",
        config=SyncScheduleConfig.model_validate({"mode": mode}),
    )
    schedule = await engine.schedules.create(body)

    assert engine.job.start_with_context(manual)
    await engine.schedules.run_now(schedule.id)

    async def waiting_for_the_slot() -> bool:
        return [entry.run_status for entry in await engine.schedules.all()] == [
            "waiting"
        ]

    async with asyncio.timeout(2):
        await publisher.wait_until(waiting_for_the_slot)
    assert order == ["manual"]

    release.set()
    await asyncio.wait_for(engine.schedules.wait_for_pending_runs(), timeout=HANG_GUARD)
    assert order == ["manual", mode]
    await engine.schedules.stop()


async def test_run_sync_broadcasts_progress_and_saves_completed_snapshot(
    tmp_path: Path,
    database: Database,
) -> None:
    """run_sync drives its lifecycle through the managed job context."""
    provider = FakeProvider()
    probe = JobProbe(JobKind.SYNC, database)

    await sync_runner_module.run_sync(
        probe.context,
        library_ids=["1:1"],
        provider_registry=NoopProviderRegistry(provider),
        reconciler=FakeReconciler(),
        config_dir=tmp_path,
        tmdb_seasons=NoTmdbShows(),
        enrichment=NoTmdbFacts(),
        collections=NoCollections(),
        groups=NoGroups(),
    )

    assert provider.calls == [{"library_ids": ["1:1"]}]
    assert probe.names() == [
        "sync.started",
        "sync.progress",
        "sync.progress",
        "sync.progress",
        "sync.progress",
        "sync.progress",
        "sync.completed",
    ]
    assert probe.events[0][1]["total"] is None
    # Staging counts what it reads; the staged listing then fixes the total
    # before the first item is reconciled.
    listed = len(normalized_items())
    assert (probe.events[2][1]["read"], probe.events[2][1]["total"]) == (listed, None)
    assert probe.events[3][1]["total"] == listed
    assert probe.events[3][1]["done"] == 0
    assert (
        JobLogEntry.model_validate(probe.events[4][1]["log"]).format()
        == "[Plex] Added One - pulled"
    )
    assert (
        JobLogEntry.model_validate(probe.events[5][1]["log"]).format()
        == "[Plex] Unchanged Two - checked"
    )
    assert {payload["total"] for _, payload in probe.events[3:]} == {listed}

    terminal = probe.terminal()
    last_event = terminal.event
    last_payload = terminal.payload.model_dump(mode="json")
    assert last_event == "sync.completed"
    assert last_payload["done"] == 2
    assert last_payload["log_targets"] == {
        JobOutcome.STARTED: 1,
        JobOutcome.ADDED: 1,
        JobOutcome.UNCHANGED: 1,
    }
    assert last_payload["finished_at"]
    assert last_payload["job"]["status"] == "completed"


class QuietProvider(FakeProvider):
    """Provider that reconciles nothing and never inspects the stop check."""

    @override
    async def iter_items(
        self,
        library_ids: list[str] | None = None,
    ) -> AsyncIterator[list[ServerItem]]:
        yield []


class QuietReconciler(FakeReconciler):
    @override
    async def sync_staged(
        self,
        listing: Any,
        turn: ServerTurn,
        *,
        library_ids: list[str] | None,
        report: Report,
        stop_check: SyncStopCheck | None,
    ) -> SyncResult:
        return SyncResult()


async def test_run_sync_reports_stopped_when_cancellation_is_requested(
    tmp_path: Path,
    database: Database,
) -> None:
    """A cancelled run must end 'stopped', not 'completed'."""
    probe = JobProbe(JobKind.SYNC, database, stop_requested=True)

    await sync_runner_module.run_sync(
        probe.context,
        provider_registry=NoopProviderRegistry(QuietProvider()),
        reconciler=QuietReconciler(),
        config_dir=tmp_path,
        tmdb_seasons=NoTmdbShows(),
        enrichment=NoTmdbFacts(),
        collections=NoCollections(),
        groups=NoGroups(),
    )

    assert probe.names()[-1] == "sync.stopped"
    payload = probe.terminal().payload.model_dump(mode="json")
    assert payload["job"]["status"] == "stopped"


async def test_run_sync_provider_error_fails_the_job(
    tmp_path: Path, database: Database
) -> None:
    """A provider error is reported as an error count, not a failed run.

    The reconciliation error is handled inside the run so partial progress is
    still reported; only an error outside that boundary fails the job.
    """

    class ExplodingProvider(FakeProvider):
        @override
        async def iter_items(
            self,
            library_ids: list[str] | None = None,
        ) -> AsyncIterator[list[ServerItem]]:
            raise ValueError("provider exploded")
            yield []

    probe = JobProbe(JobKind.SYNC, database)

    await sync_runner_module.run_sync(
        probe.context,
        provider_registry=NoopProviderRegistry(ExplodingProvider()),
        reconciler=FakeReconciler(),
        config_dir=tmp_path,
        tmdb_seasons=NoTmdbShows(),
        enrichment=NoTmdbFacts(),
        collections=NoCollections(),
        groups=NoGroups(),
    )

    assert probe.names()[-1] == "sync.failed"
    payload = probe.terminal().payload.model_dump(mode="json")
    assert payload["log_targets"].get("Error", 0) == 1


async def test_run_sync_reports_failed_when_the_run_itself_raises(
    tmp_path: Path,
    database: Database,
) -> None:
    """An error outside the reconciliation boundary ends the job 'failed'."""

    class ExplodingRegistry(NoopProviderRegistry):
        @override
        def providers(self) -> list[Any]:
            raise ValueError("registry unavailable")

    probe = JobProbe(JobKind.SYNC, database)

    await sync_runner_module.run_sync(
        probe.context,
        provider_registry=ExplodingRegistry(),
        reconciler=FakeReconciler(),
        config_dir=tmp_path,
        tmdb_seasons=NoTmdbShows(),
        enrichment=NoTmdbFacts(),
        collections=NoCollections(),
        groups=NoGroups(),
    )

    assert probe.names()[-1] == "sync.failed"
    payload = probe.terminal().payload.model_dump(mode="json")
    assert payload["log_targets"].get("Error", 0) == 1
    assert payload["job"]["error"]["message"]


async def test_run_sync_starts_no_second_sync_while_one_runs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    app_config: Settings,
    database: Database,
) -> None:
    engine = make_engine(
        FakeProvider(), app_config=app_config, database=database, config_dir=tmp_path
    )
    release = asyncio.Event()

    async def slow_sync(_context: JobContext, **_kwargs: Any) -> None:
        await release.wait()

    monkeypatch.setattr(module, "_run_sync", slow_sync)
    body = SyncRunRequest(library_ids=["1:1"])
    assert engine.run_sync(body).status is Status.STARTED
    assert engine.job.running is True
    assert engine.run_sync(body).status is Status.ALREADY_RUNNING

    release.set()
    task = engine.job.task
    if task is not None:
        await task
    await engine.job.wait_idle()
    assert engine.job.running is False


@pytest.mark.parametrize("phase", ["collection listing", "TMDB lookup"])
async def test_full_sync_stop_interrupts_collection_requests_and_frees_the_slot(
    phase: str,
    tmp_path: Path,
    *,
    app_config: Settings,
    database: Database,
) -> None:
    entered = asyncio.Event()
    cancelled = asyncio.Event()
    app_config.TMDB_READ_ACCESS_TOKEN = SecretStr("key")

    async def wait_for_cancel() -> None:
        entered.set()
        try:
            await asyncio.Future[None]()
        finally:
            cancelled.set()

    class Provider(FakeProvider):
        def __init__(self) -> None:
            super().__init__()
            self.collections = Listing(self)

        @override
        async def list_collections(self) -> list[ServerCollection]:
            if phase == "collection listing":
                await wait_for_cancel()
            return [
                ServerCollection(
                    id="saga",
                    title="Saga",
                    member_ids=("server-42",),
                    media_type=MediaType.MOVIE,
                )
            ]

    class Tmdb(TMDBClient):
        def __init__(self) -> None:
            pass

        @override
        async def get_facts(
            self, media_type: MediaType, tmdb_id: int, region: str
        ) -> TmdbFacts | None:
            await wait_for_cancel()
            return None

    publisher = RecordingPublisher()
    engine = SyncEngine(
        tmdb_client=Tmdb(),
        config_dir=tmp_path,
        downloads=NoopDownloads(),
        asset_locks=KeyedLock[int | str](),
        provider_registry=NoopProviderRegistry(Provider()),
        scheduler=SchedulerService(app_config=app_config),
        publisher=publisher,
        library_gate=LibraryGate(),
        local_assets=make_local_assets(app_config=app_config, database=database),
        app_config=app_config,
        database=database,
        groups=NoGroups(),
        server_copies=unused(ServerCopies),
    )
    try:
        engine.run_sync(SyncRunRequest())
        await asyncio.wait_for(entered.wait(), 3)
        assert engine.job.request_stop()
        await asyncio.wait_for(engine.job.wait_idle(), 2)
        assert cancelled.is_set()
        assert not engine.job.running
        terminal = [
            name
            for name, _ in publisher.events
            if name in {"sync.completed", "sync.failed", "sync.stopped"}
        ]
        assert terminal == ["sync.stopped"]
    finally:
        await engine.stop()


@pytest.mark.parametrize(
    "failure", [None, "fetch", "server", "reconcile", "partial", "cancel"]
)
async def test_incremental_sync_forwards_items_and_preserves_failed_checkpoints(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    app_config: Settings,
    database: Database,
    failure: str | None,
) -> None:
    checkpoint = datetime(2026, 1, 1, tzinfo=UTC)
    now = datetime(2026, 2, 1, tzinfo=UTC)
    monkeypatch.setattr(module, "utc_now", lambda: now)
    items = normalized_items()
    reconciled: list[list[ServerItem]] = []
    queued: list[list[int]] = []

    class Provider(FakeProvider):
        @override
        async def iter_items_since(
            self, since: datetime, library_ids: list[str] | None = None
        ) -> AsyncIterator[list[ServerItem]]:
            # A poll looks again at the minutes before its checkpoint.
            assert since == checkpoint - module.POLL_OVERLAP
            assert timedelta(0) < module.POLL_OVERLAP
            assert library_ids == ["1:movies"]
            if failure == "cancel":
                raise asyncio.CancelledError
            if failure == "fetch":
                raise OSError("provider enumeration failed")
            if failure == "server":
                raise MediaServerError("Plex stopped answering")
            yield items

    engine = make_engine(
        Provider(), app_config=app_config, database=database, config_dir=tmp_path
    )

    async def recent(
        server_items: list[ServerItem], _turn: ServerTurn, **kwargs: Any
    ) -> SyncResult:
        assert server_items is items
        reconciled.append(server_items)
        if failure == "reconcile":
            raise OSError("outer reconciliation failed")
        report: Report = kwargs["report"]
        await report(JobOutcome.ADDED, "Ten", "new library item", count=2)
        await report(JobOutcome.UNCHANGED, "Eleven", "matches")
        if failure == "partial":
            await report(JobOutcome.ERROR, "Twelve", "disk unavailable")
        return SyncResult(created_item_ids=[10, 12])

    async def downloads(item_ids: list[int], **kwargs: Any) -> QueuedDownloads:
        assert kwargs["database"] is database
        assert kwargs["downloads"] is engine.downloads
        assert kwargs["include_art"] is True
        assert kwargs["theme_order"] == "off"
        queued.append(item_ids)
        return QueuedDownloads(art=1)

    read: list[list[int]] = []

    async def read_new(_enrichment: TmdbEnrichment, item_ids: list[int]) -> int:
        read.append(item_ids)
        return len(item_ids)

    monkeypatch.setattr(engine.reconciler, "sync_recent", recent)
    monkeypatch.setattr(module, "queue_overturedb_downloads_for_items", downloads)
    monkeypatch.setattr(TmdbEnrichment, "read_new", read_new)
    body = SyncScheduleWrite(
        name="New media",
        cron_expression="*/15 * * * *",
        config=SyncScheduleConfig(
            mode="incremental", library_ids=["1:movies"], download_overturedb_art=True
        ),
    )
    schedule = await engine.schedules.create(body)
    async with database.write_session() as session:
        record = await session.get(SavedSchedule, schedule.id)
        assert record is not None
        record.state = {"checkpoints": {"1": checkpoint.isoformat()}}
        session.add(record)

    await engine.schedules.run_now(schedule.id)
    await asyncio.wait_for(engine.schedules.wait_for_pending_runs(), timeout=HANG_GUARD)
    await engine.job.wait_idle()

    assert bool(reconciled) is (failure not in {"fetch", "server", "cancel"})
    assert queued == ([[10, 12]] if failure in {None, "partial"} else [])
    # New titles get their TMDB facts in the poll that found them.
    # An unreachable server added nothing, and leaves the other servers' polls alone.
    expected: dict[str | None, list[list[int]]] = {
        None: [[10, 12]],
        "partial": [[10, 12]],
        "server": [[]],
    }
    assert read == expected.get(failure, [])
    [saved] = await engine.schedules.all()
    assert saved.state.checkpoints.get(1) == (now if failure is None else checkpoint)
    if failure is None:
        assert saved.last_run is not None
        assert saved.last_run.duration_seconds is not None
        assert saved.last_run.counts == {"added": 2, "queued": 1}
        assert not saved.last_run.failed
    await engine.schedules.stop()


async def test_first_incremental_poll_only_sets_the_checkpoint(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    app_config: Settings,
    database: Database,
) -> None:
    now = datetime(2026, 2, 1, tzinfo=UTC)
    monkeypatch.setattr(module, "utc_now", lambda: now)

    class Provider(FakeProvider):
        @override
        async def iter_items_since(
            self, since: datetime, library_ids: list[str] | None = None
        ) -> AsyncIterator[list[ServerItem]]:
            raise AssertionError("the first poll must not enumerate the server")
            yield []

    engine = make_engine(
        Provider(), app_config=app_config, database=database, config_dir=tmp_path
    )
    body = SyncScheduleWrite(
        name="New media",
        cron_expression="*/15 * * * *",
        config=SyncScheduleConfig(mode="incremental"),
    )
    schedule = await engine.schedules.create(body)

    await engine.schedules.run_now(schedule.id)
    await asyncio.wait_for(engine.schedules.wait_for_pending_runs(), timeout=HANG_GUARD)

    [saved] = await engine.schedules.all()
    assert saved.state.checkpoints.get(1) == now
    assert saved.last_run is not None
    assert saved.last_run.counts == {}
    assert saved.last_run_at is not None
    # The poll reports to its schedule and leaves no result behind.
    assert JobKind.SYNC not in await job_results.latest_runs(database)
    assert engine.job.final_snapshot is None
    await engine.schedules.stop()


async def test_a_poll_replaces_a_manual_result_and_retires_its_own(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    app_config: Settings,
    database: Database,
) -> None:
    async def manual_sync(context: JobContext, **_kwargs: Any) -> None:
        async with run_managed_job(context, JobTally()) as job:
            await job.started()

    monkeypatch.setattr(module, "_run_sync", manual_sync)
    engine = make_engine(
        FakeProvider(), app_config=app_config, database=database, config_dir=tmp_path
    )
    engine.run_sync(SyncRunRequest(library_ids=["1:1"]))
    await engine.job.wait_idle()
    # A run started by hand keeps its result.
    assert engine.job.final_snapshot is not None
    assert JobKind.SYNC in await job_results.latest_runs(database)

    schedule = await engine.schedules.create(
        SyncScheduleWrite(
            name="New media",
            cron_expression="*/15 * * * *",
            config=SyncScheduleConfig(mode="incremental"),
        )
    )
    await engine.schedules.run_now(schedule.id)
    await asyncio.wait_for(engine.schedules.wait_for_pending_runs(), timeout=HANG_GUARD)

    assert engine.job.final_snapshot is None
    assert JobKind.SYNC not in await job_results.latest_runs(database)
    await engine.schedules.stop()


@pytest.mark.parametrize("boundary", ["fetch", "reconcile", "registry"])
async def test_full_sync_oserror_has_one_terminal_event(
    tmp_path: Path, boundary: str, database: Database
) -> None:
    class Provider(FakeProvider):
        @override
        async def iter_items(
            self, library_ids: list[str] | None = None
        ) -> AsyncIterator[list[ServerItem]]:
            if boundary == "fetch":
                raise OSError("enumeration failed")
            yield self.items

    class Reconciler(FakeReconciler):
        @override
        async def sync_staged(
            self,
            listing: Any,
            turn: ServerTurn,
            *,
            library_ids: list[str] | None,
            report: Report,
            stop_check: SyncStopCheck | None,
        ) -> SyncResult:
            assert boundary != "fetch", (
                "failed enumeration must never reconcile or remove items"
            )
            raise OSError("outer reconciliation failed")

    class Registry(NoopProviderRegistry):
        @override
        def providers(self) -> list[Any]:
            if boundary == "registry":
                raise OSError("registry failed")
            return super().providers()

    probe = JobProbe(JobKind.SYNC, database)
    await sync_runner_module.run_sync(
        probe.context,
        library_ids=["1:1"],
        provider_registry=Registry(Provider()),
        reconciler=Reconciler(),
        config_dir=tmp_path,
        tmdb_seasons=NoTmdbShows(),
        enrichment=NoTmdbFacts(),
        collections=NoCollections(),
        groups=NoGroups(),
    )
    terminal = probe.terminal()
    event = terminal.event
    payload = terminal.payload.model_dump(mode="json")
    assert event == "sync.failed"
    assert payload["log_targets"].get("Error", 0) == 1
    assert (
        len(
            [
                name
                for name in probe.names()
                if name in {"sync.completed", "sync.stopped", "sync.failed"}
            ]
        )
        == 1
    )


@pytest.mark.parametrize("fetch_fails", [False, True])
async def test_full_engine_reconciles_normalized_items_only_after_successful_fetch(
    tmp_path: Path,
    app_config: Settings,
    database: Database,
    fetch_fails: bool,
) -> None:
    async with database.write_session() as session:
        session.add_all(
            [
                served_item(
                    id=1,
                    media_type=MediaType.MOVIE,
                    title="Old",
                    library_id="1:1",
                    server_item_id="old",
                ),
                served_item(
                    id=2,
                    media_type=MediaType.MOVIE,
                    title="Outside",
                    library_id="1:2",
                    server_item_id="outside",
                ),
            ]
        )

    class Provider(FakeProvider):
        @override
        async def iter_items(
            self, library_ids: list[str] | None = None
        ) -> AsyncIterator[list[ServerItem]]:
            assert library_ids == ["1:1"]
            if fetch_fails:
                raise OSError("enumeration failed")
            yield self.items

    publisher = RecordingPublisher()
    image_workers = ImageWorkers(app_config.IMAGE_WORKERS)
    engine = SyncEngine(
        tmdb_client=unused(TMDBClient),
        config_dir=tmp_path,
        downloads=NoopDownloads(),
        asset_locks=KeyedLock[int | str](),
        provider_registry=NoopProviderRegistry(Provider()),
        scheduler=SchedulerService(app_config=app_config),
        publisher=publisher,
        library_gate=LibraryGate(),
        local_assets=make_local_assets(
            app_config=app_config, database=database, image_workers=image_workers
        ),
        app_config=app_config,
        database=database,
        groups=NoGroups(),
        server_copies=unused(ServerCopies),
    )
    try:
        engine.run_sync(SyncRunRequest(library_ids=["1:1"]))
        task = engine.job.task
        assert task is not None
        await asyncio.wait_for(task, 3)
        async with database.read_session() as session:
            ids = await copy_ids(session)
            rows = {
                ids[item.id or 0]: item
                for item in (await session.exec(select(MediaItem))).all()
            }
        assert rows["outside"].server_removed_at is None
        assert (rows["old"].server_removed_at is not None) is (not fetch_fails)
        assert ("server-42" in rows) is (not fetch_fails)
        if not fetch_fails:
            item = rows["server-42"]
            async with database.read_session() as session:
                [copy] = await CopyRepository(session).of_item(item.id or 0)
            assert (item.title, item.year, item.tmdb_id, copy.library_id) == (
                "Forwarded movie",
                2026,
                42,
                "1:1",
            )
        terminal = [
            (name, payload)
            for name, payload in publisher.events
            if name in {"sync.completed", "sync.failed", "sync.stopped"}
        ]
        assert len(terminal) == 1
        assert terminal[0][1]["log_targets"].get("Error", 0) == int(fetch_fails)
        if fetch_fails:
            assert all(
                not name.startswith("library.item.") for name, _ in publisher.events
            )
    finally:
        image_workers.shutdown()


@pytest.mark.parametrize(
    ("items", "include_collections"), [(True, True), (True, False), (False, True)]
)
async def test_full_sync_collection_phase_respects_target(
    tmp_path: Path, *, items: bool, include_collections: bool, database: Database
) -> None:
    class CollectionsProbe(NoCollections):
        def __init__(self) -> None:
            self.called = False

        @override
        async def run(self, *_args: object, **_kwargs: object) -> None:
            self.called = True

    class FactsProbe(NoTmdbFacts):
        def __init__(self) -> None:
            self.library_ids: list[list[str] | None] = []

        @override
        async def run(self, *_args: object, **kwargs: Any) -> int:
            self.library_ids.append(kwargs["library_ids"])
            return 0

    collections = CollectionsProbe()
    facts = FactsProbe()
    provider = FakeProvider()
    probe = JobProbe(JobKind.SYNC, database)
    await sync_runner_module.run_sync(
        probe.context,
        library_ids=["1:1"],
        items=items,
        include_collections=include_collections,
        provider_registry=NoopProviderRegistry(provider),
        reconciler=FakeReconciler(),
        config_dir=tmp_path,
        tmdb_seasons=NoTmdbShows(),
        enrichment=facts,
        collections=collections,
        groups=NoGroups(),
    )
    # Without items, only the collections are synced.
    assert provider.calls == ([{"library_ids": ["1:1"]}] if items else [])
    assert collections.called is include_collections
    # Criteria test TMDB facts, so every target reads them for its libraries.
    assert facts.library_ids == [["1:1"]]
    assert probe.names()[-1] == "sync.completed"


async def test_only_a_full_sync_its_cron_starts_names_its_schedule(
    tmp_path: Path, app_config: Settings, database: Database
) -> None:
    publisher = RecordingPublisher()
    engine = make_engine(
        FakeProvider(),
        publisher,
        app_config=app_config,
        database=database,
        config_dir=tmp_path,
    )
    schedule = await engine.schedules.create(
        SyncScheduleWrite(
            name="Nightly",
            cron_expression="0 3 * * *",
            config=SyncScheduleConfig(mode="full"),
        )
    )

    await engine.schedules.start()
    await engine.schedules.scheduler.trigger_job(f"saved_schedule:{schedule.id}")
    await asyncio.wait_for(engine.schedules.wait_for_pending_runs(), timeout=HANG_GUARD)
    await engine.schedules.run_now(schedule.id)
    await asyncio.wait_for(engine.schedules.wait_for_pending_runs(), timeout=HANG_GUARD)

    by_cron, by_hand = [
        payload for event, payload in publisher.events if event == "sync.completed"
    ]
    assert by_cron["schedule"] == "Nightly"
    # Run now runs the schedule's settings, but a person started it.
    assert by_hand["schedule"] is None
    await engine.schedules.stop()


async def test_a_scheduled_full_sync_names_its_schedule_and_retires_even_errors(
    tmp_path: Path, app_config: Settings, database: Database
) -> None:
    publisher = RecordingPublisher()
    engine = make_engine(
        FakeProvider(),
        publisher,
        app_config=app_config,
        database=database,
        config_dir=tmp_path,
    )
    schedule = await engine.schedules.create(
        SyncScheduleWrite(
            name="Nightly",
            cron_expression="0 3 * * *",
            config=SyncScheduleConfig(mode="full"),
        )
    )

    await engine.schedules.run_now(schedule.id)
    await asyncio.wait_for(engine.schedules.wait_for_pending_runs(), timeout=HANG_GUARD)

    [payload] = [
        payload for event, payload in publisher.events if event == "sync.completed"
    ]
    assert payload["log_targets"].get("Error", 0)
    # Its schedule records the errors, so even this result leaves the Sync tab.
    assert engine.job.final_snapshot is None
    assert JobKind.SYNC not in await job_results.latest_runs(database)
    [saved] = await engine.schedules.all()
    assert saved.last_run is not None
    assert not saved.last_run.failed
    await engine.schedules.stop()


async def test_a_clean_scheduled_full_sync_clears_its_own_result(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    app_config: Settings,
    database: Database,
) -> None:
    async def clean_sync(context: JobContext, **_kwargs: Any) -> None:
        async with run_managed_job(context, JobTally()) as job:
            await job.started()
            await job.report(JobOutcome.ADDED, "Movie", "new")

    monkeypatch.setattr(module, "_run_sync", clean_sync)
    publisher = RecordingPublisher()
    engine = make_engine(
        FakeProvider(),
        publisher,
        app_config=app_config,
        database=database,
        config_dir=tmp_path,
    )
    schedule = await engine.schedules.create(
        SyncScheduleWrite(
            name="Nightly",
            cron_expression="0 3 * * *",
            config=SyncScheduleConfig(mode="full"),
        )
    )

    await engine.schedules.run_now(schedule.id)
    await asyncio.wait_for(engine.schedules.wait_for_pending_runs(), timeout=HANG_GUARD)

    assert engine.job.final_snapshot is None
    [cleared] = [
        payload
        for event, payload in publisher.events
        if event == "job.snapshot.cleared"
    ]
    assert cleared["kind"] == JobKind.SYNC
    assert JobKind.SYNC not in await job_results.latest_runs(database)
    [saved] = await engine.schedules.all()
    assert saved.last_run is not None
    assert saved.last_run.counts == {"added": 1}
    await engine.schedules.stop()


async def test_full_sync_can_sync_chosen_groups_and_collections_instead(
    tmp_path: Path,
    database: Database,
) -> None:
    class Groups:
        def __init__(self) -> None:
            self.synced: list[tuple[str, list[str] | None]] = []
            self.collections: list[list[int]] = []

        async def names(self) -> list[str]:
            return ["Sagas", "Ungrouped"]

        async def sync(
            self,
            name: str,
            report: Report,
            *,
            library_ids: list[str] | None = None,
        ) -> None:
            self.synced.append((name, library_ids))
            await report(JobOutcome.ERROR, "Broken", "refused", finished=False)

        async def sync_collections(
            self, collection_ids: list[int], report: Report
        ) -> None:
            self.collections.append(collection_ids)
            await report(JobOutcome.ERROR, "Alien", "refused", finished=False)

    class EveryCollection(NoCollections):
        @override
        async def run(self, *_args: object, **_kwargs: object) -> None:
            raise AssertionError("Chosen groups must not refresh every collection")

    groups = Groups()
    probe = JobProbe(JobKind.SYNC, database)
    await sync_runner_module.run_sync(
        probe.context,
        library_ids=["1:1"],
        include_collections=False,
        collection_groups=["Sagas", "Gone"],
        collection_ids=[7, 9],
        provider_registry=NoopProviderRegistry(FakeProvider()),
        reconciler=FakeReconciler(),
        config_dir=tmp_path,
        tmdb_seasons=NoTmdbShows(),
        enrichment=NoTmdbFacts(),
        collections=EveryCollection(),
        groups=groups,
    )

    # Chosen collections sync whole, whatever libraries the run covers.
    assert (groups.synced, groups.collections) == ([("Sagas", ["1:1"])], [[7, 9]])
    assert probe.names()[-1] == "sync.completed"
    payload = probe.terminal().payload.model_dump(mode="json")
    assert payload["log_targets"].get("Error", 0) == 2


async def test_syncing_every_collection_reads_the_server_then_syncs_every_group(
    tmp_path: Path,
    database: Database,
) -> None:
    """Every collection Overture manages is sent its members and settings."""
    order: list[str] = []

    class Groups(CollectionGroupRunner):
        @override
        async def names(self) -> list[str]:
            return ["Sagas", "Ungrouped"]

        @override
        async def sync(
            self,
            name: str,
            report: Report,
            *,
            library_ids: list[str] | None = None,
        ) -> None:
            order.append(f"{name}:{library_ids}")

        @override
        async def sync_collections(
            self, collection_ids: list[int], report: Report
        ) -> None:
            raise AssertionError("Every collection covers each one")

    class ReadServer(NoCollections):
        @override
        async def run(self, *_args: object, **_kwargs: object) -> None:
            order.append("read")

    probe = JobProbe(JobKind.SYNC, database)
    await sync_runner_module.run_sync(
        probe.context,
        items=False,
        provider_registry=NoopProviderRegistry(FakeProvider()),
        reconciler=FakeReconciler(),
        config_dir=tmp_path,
        tmdb_seasons=NoTmdbShows(),
        enrichment=NoTmdbFacts(),
        collections=ReadServer(),
        groups=Groups(),
    )

    assert order == ["read", "Sagas:None", "Ungrouped:None"]
    assert probe.names()[-1] == "sync.completed"


class DownProvider(FakeProvider):
    """A server that was down and still does not answer its probe."""

    async def test_connection(self) -> bool:
        return False

    @override
    async def iter_items(
        self,
        library_ids: list[str] | None = None,
    ) -> AsyncIterator[list[ServerItem]]:
        raise AssertionError("A run against a down server must not list items")
        yield []


async def test_run_sync_fails_at_once_while_the_media_server_is_down(
    tmp_path: Path,
    database: Database,
) -> None:
    provider = DownProvider()
    registry = NoopProviderRegistry(provider)
    registry.get(TEST_SERVER_ID).health.record(
        MediaServerState.UNREACHABLE, "Plex is not answering"
    )
    probe = JobProbe(JobKind.SYNC, database)

    await sync_runner_module.run_sync(
        probe.context,
        provider_registry=registry,
        reconciler=FakeReconciler(),
        config_dir=tmp_path,
        tmdb_seasons=NoTmdbShows(),
        enrichment=NoTmdbFacts(),
        collections=NoCollections(),
        groups=NoGroups(),
    )

    assert probe.names()[-1] == "sync.failed"
    payload = probe.terminal().payload.model_dump(mode="json")
    assert payload["job"]["error"]["message"] == "Plex is not answering"


async def test_run_sync_leaves_out_a_server_that_fails_while_it_is_listed(
    tmp_path: Path,
    database: Database,
) -> None:
    class Failing(FakeProvider):
        def __init__(self) -> None:
            super().__init__()
            self.server_id = TEST_SERVER_ID + 1
            self.server = TEST_SERVER.model_copy(update={"name": "Jellyfin"})
            self.health = MediaServerHealthTracker()

        @override
        async def iter_items(
            self,
            library_ids: list[str] | None = None,
        ) -> AsyncIterator[list[ServerItem]]:
            raise MediaServerError("Jellyfin stopped answering")
            yield []

    lead, failing = FakeProvider(), Failing()

    class TwoServers(NoopProviderRegistry):
        @override
        def server_ids(self) -> list[int]:
            return [TEST_SERVER_ID, TEST_SERVER_ID + 1]

        @override
        def get(self, server_id: int) -> Any:
            return lead if server_id == TEST_SERVER_ID else failing

    registry = TwoServers(lead)
    reconciled: list[int] = []
    read: list[list[int]] = []

    class Reconciler(FakeReconciler):
        @override
        async def sync_staged(
            self,
            listing: Any,
            turn: ServerTurn,
            *,
            library_ids: list[str] | None,
            report: Report,
            stop_check: SyncStopCheck | None,
        ) -> SyncResult:
            reconciled.append(turn.server_id)
            return SyncResult()

    class Collections(CollectionSync):
        def __init__(self) -> None:
            pass

        @override
        async def run(
            self,
            job: ManagedJob[JobTally],
            providers: Sequence[Provider],
            *,
            library_ids: list[str] | None,
            theme_order: IncrementalThemeOrder = IncrementalThemeOrder.OFF,
        ) -> None:
            read.append([provider.server_id for provider in providers])

    async with database.write_session() as session:
        session.add(
            MediaServer(
                id=failing.server_id,
                key="jellyfin",
                title="Jellyfin",
                server_type=ServerType.JELLYFIN,
                identity="jellyfin",
            )
        )
    probe = JobProbe(JobKind.SYNC, database)
    await sync_runner_module.run_sync(
        probe.context,
        provider_registry=registry,
        reconciler=Reconciler(),
        config_dir=tmp_path,
        tmdb_seasons=NoTmdbShows(),
        enrichment=NoTmdbFacts(),
        collections=Collections(),
        groups=NoGroups(),
    )

    # The server that answered is synced; the other is reported and left as it was.
    assert reconciled == [TEST_SERVER_ID]
    assert read == [[TEST_SERVER_ID]]
    terminal = probe.terminal()
    assert terminal.event == "sync.completed"
    assert terminal.payload.model_dump(mode="json")["log_targets"]["Error"] == 1


async def test_staged_listing_takes_empty_pages_and_refuses_nameless_items(
    tmp_path: Path,
) -> None:
    async with StagedListing(tmp_path / "provider.sqlite") as listing:
        await listing.append([])
        with pytest.raises(MediaServerError, match="missing item IDs"):
            await listing.append([replace(normalized_items()[0], id="")])
        assert await listing.count() == 0


async def test_staged_listing_that_cannot_open_has_nothing_to_close(
    tmp_path: Path,
) -> None:
    with pytest.raises(sqlite3.OperationalError):
        async with StagedListing(tmp_path / "missing" / "provider.sqlite"):
            raise AssertionError("A listing that failed to open is never entered")


class Sagas(NoGroups):
    """One server's two groups, each sync recorded and then *ending* as a test says."""

    def __init__(self, ending: Callable[[], None] = lambda: None) -> None:
        self.synced: list[str] = []
        self._ending = ending

    @override
    async def names(self) -> list[str]:
        return ["First", "Second"]

    @override
    async def sync(
        self, name: str, report: Report, *, library_ids: list[str] | None = None
    ) -> None:
        self.synced.append(name)
        self._ending()


async def _run(
    probe: JobProbe,
    config_dir: Path,
    *,
    provider: FakeProvider | None = None,
    reconciler: LibraryReconciler | None = None,
    groups: CollectionGroupRunner | None = None,
    items: bool = True,
    collections: bool = True,
) -> None:
    await sync_runner_module.run_sync(
        probe.context,
        items=items,
        provider_registry=NoopProviderRegistry(
            provider or QuietProvider(), collections=collections
        ),
        reconciler=reconciler or QuietReconciler(),
        config_dir=config_dir,
        tmdb_seasons=NoTmdbShows(),
        enrichment=NoTmdbFacts(),
        collections=NoCollections(),
        groups=groups or NoGroups(),
    )


async def test_a_group_that_fails_leaves_the_next_to_sync(
    tmp_path: Path, database: Database
) -> None:
    def broken() -> None:
        raise MediaServerError("Plex refused")

    groups = Sagas(broken)
    probe = JobProbe(JobKind.SYNC, database)

    await _run(probe, tmp_path, groups=groups, items=False)

    assert groups.synced == ["First", "Second"]
    terminal = probe.terminal()
    assert terminal.event == "sync.completed"
    assert terminal.payload.model_dump(mode="json")["log_targets"]["Error"] == 2


async def test_a_stop_between_groups_leaves_the_rest(
    tmp_path: Path, database: Database
) -> None:
    probe = JobProbe(JobKind.SYNC, database)
    groups = Sagas(probe.request_stop)

    await _run(probe, tmp_path, groups=groups, items=False)

    assert groups.synced == ["First"]
    assert probe.names()[-1] == "sync.stopped"


async def test_no_group_is_synced_where_no_server_has_collections(
    tmp_path: Path,
    database: Database,
) -> None:
    groups = Sagas()
    probe = JobProbe(JobKind.SYNC, database)

    await _run(probe, tmp_path, groups=groups, collections=False)

    assert groups.synced == []
    assert probe.names()[-1] == "sync.completed"


async def test_a_stop_while_listing_reconciles_nothing(
    tmp_path: Path, database: Database
) -> None:
    probe = JobProbe(JobKind.SYNC, database)

    class Stopping(FakeProvider):
        @override
        async def iter_items(
            self, library_ids: list[str] | None = None
        ) -> AsyncIterator[list[ServerItem]]:
            probe.request_stop()
            yield self.items

    # A reconciler that fails the test if it is handed the listing.
    await _run(probe, tmp_path, provider=Stopping(), reconciler=FakeReconciler())

    assert probe.names()[-1] == "sync.stopped"


@pytest.mark.parametrize("stopped", [True, False])
async def test_libraries_are_followed_only_once_every_item_was_seen(
    tmp_path: Path, *, stopped: bool, database: Database
) -> None:
    probe = JobProbe(JobKind.SYNC, database)
    followed: list[int] = []

    class Moving(QuietReconciler):
        @override
        async def sync_staged(
            self,
            listing: Any,
            turn: ServerTurn,
            *,
            library_ids: list[str] | None,
            report: Report,
            stop_check: SyncStopCheck | None,
        ) -> SyncResult:
            if stopped:
                probe.request_stop()
            return SyncResult()

        @override
        async def follow_moved_libraries(
            self, moves: Counter[tuple[str, MediaType, str]]
        ) -> list[tuple[str, str]]:
            followed.append(len(moves))
            return [("1:old", "1:new")]

    await _run(probe, tmp_path, reconciler=Moving())

    assert followed == ([] if stopped else [0])
    assert probe.names()[-1] == ("sync.stopped" if stopped else "sync.completed")


async def test_a_sync_cancelled_without_a_stop_stays_cancelled(
    tmp_path: Path,
    database: Database,
) -> None:
    listing = asyncio.Event()

    class Waiting(FakeProvider):
        @override
        async def iter_items(
            self, library_ids: list[str] | None = None
        ) -> AsyncIterator[list[ServerItem]]:
            listing.set()
            await asyncio.Event().wait()
            yield []

    probe = JobProbe(JobKind.SYNC, database)
    run = asyncio.create_task(_run(probe, tmp_path, provider=Waiting()))
    async with asyncio.timeout(HANG_GUARD):
        await listing.wait()
        run.cancel()
        with pytest.raises(asyncio.CancelledError):
            await run


def _reconciler(app_config: Settings, database: Database) -> LibraryReconciler:
    return LibraryReconciler(
        publisher=NullEventPublisher(),
        local_assets=make_local_assets(app_config=app_config, database=database),
        downloads=NoopDownloads(),
        app_config=app_config,
        database=database,
    )


async def test_an_item_matching_too_many_claimed_titles_is_left_out(
    monkeypatch: pytest.MonkeyPatch, *, app_config: Settings, database: Database
) -> None:
    monkeypatch.setattr(reconciler_module, "_MATCH_LIMIT", 1)
    first = normalized_items()[0]

    _, report = await sync_full(
        _reconciler(app_config, database), [first, replace(first, id="server-43")]
    )

    assert (report[JobOutcome.ADDED], report[JobOutcome.ERROR]) == (1, 1)


async def test_a_title_deleted_while_its_item_is_read_is_left_to_the_next_sync(
    monkeypatch: pytest.MonkeyPatch, *, app_config: Settings, database: Database
) -> None:
    async with database.write_session() as session:
        session.add(
            served_item(
                id=1,
                media_type=MediaType.MOVIE,
                title="Movie",
                server_item_id="server-42",
            )
        )

    async def deleted(*_args: object, **_kwargs: object) -> dict[str, str]:
        async with database.write_session() as session:
            await session.delete(await session.get_one(MediaItem, 1))
        return {}

    monkeypatch.setattr(reconciler_module, "resolve_provider_art_urls", deleted)

    _, report = await sync_full(_reconciler(app_config, database), normalized_items())

    assert report[JobOutcome.ERROR] == 1
    assert "changed during reconciliation" in report.lines[0]


async def test_a_new_titles_folder_is_read_as_it_is_added(
    tmp_path: Path, *, app_config: Settings, database: Database
) -> None:
    (tmp_path / "theme.mp3").write_bytes(MP3)
    item = replace(normalized_items()[0], folder_path=str(tmp_path))

    _, report = await sync_full(_reconciler(app_config, database), [item])

    assert report[JobOutcome.ADDED] == 1
    async with database.read_session() as session:
        [row] = (await session.exec(select(MediaItem))).all()
    assert theme_file_hash(row) is not None


async def test_an_earlier_server_holding_a_title_leads_it(
    database: Database,
) -> None:
    async with database.write_session() as session:
        session.add(
            served_item(
                id=1, media_type=MediaType.MOVIE, title="Movie", server_item_id="m"
            )
        )
    turn = ServerTurn(TEST_SERVER_ID + 1, frozenset({TEST_SERVER_ID}))

    async with database.read_session() as session:
        assert not (await turn.place(session, 1)).lead
        assert (await turn.place(session, None)).lead


async def test_collections_stay_in_a_library_no_one_replaces(
    *, app_config: Settings, database: Database
) -> None:
    reconciler = _reconciler(app_config, database)
    moves = Counter(
        {
            # A library the server still lists, and one moved to an unknown one.
            ("1:movies", MediaType.MOVIE, "1:extra"): 1,
            ("1:gone", MediaType.MOVIE, "1:unknown"): 1,
        }
    )
    async with database.write_session() as session:
        await session.merge(
            Library(
                id="1:movies", media_type=MediaType.MOVIE, server_id=1, title="Movies"
            )
        )

    assert await reconciler.follow_moved_libraries(moves) == []
