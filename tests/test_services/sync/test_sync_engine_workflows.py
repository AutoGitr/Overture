"""Sync engine workflow and scheduler tests."""

lazy import asyncio
lazy import contextlib
lazy import sqlite3
lazy import threading
lazy from collections import Counter
lazy from collections.abc import AsyncIterator, Callable, Collection, Sequence
lazy from dataclasses import replace
lazy from datetime import UTC, datetime, timedelta
lazy from functools import partial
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
lazy from overture.db.models.settings import get_app_settings
lazy from overture.db.session import Database
lazy from overture.domain import (
    AssetStatus,
    AutoUnmonitor,
    IncrementalThemeOrder,
    JobKind,
    JobOutcome,
    LifecycleStatus,
    MediaServerState,
    MediaType,
    ScheduleKind,
    ServerAsset,
    ServerType,
    TermKind,
)
lazy from overture.integrations.tmdb import TMDBClient, TmdbFacts
lazy from overture.jobs import results as job_results
lazy from overture.jobs.progress_log import Report
lazy from overture.jobs.registry import Jobs
lazy from overture.jobs.runner import ManagedJob
lazy from overture.media_servers.adapters import (
    MAX_SEASONS_PER_SHOW,
    ServerCollection,
    ServerItem,
    ServerSeason,
    ServerSection,
    image_version,
)
lazy from overture.media_servers.errors import MediaServerError
lazy from overture.media_servers.health import MediaServerHealthTracker
lazy from overture.media_servers.registry import Provider, ProviderRegistry
lazy from overture.repositories.copies import CopyRepository
lazy from overture.schemas.common import Status
lazy from overture.schemas.job_log import JobLogEntry
lazy from overture.schemas.schedules import ScheduleRunSummary
lazy from overture.schemas.sync import (
    IncrementalSyncState,
    SyncRunRequest,
    SyncScheduleConfig,
)
lazy from overture.services.image_workers import ImageWorkers
lazy from overture.services.local_assets.service import LocalAssets
lazy from overture.services.schedules.runs import ScheduleRunResult
lazy from overture.services.servers.copies import ServerCopies
lazy from overture.services.sync import engine as module
lazy from overture.services.sync import reconciler as reconciler_module
lazy from overture.services.sync import staging as staging_module
lazy from overture.services.sync.collection_sync import CollectionSync
lazy from overture.services.sync.engine import SyncEngine
lazy from overture.services.sync.reconciler import (
    LibraryReconciler,
    ServerRun,
)
lazy from overture.services.sync.runner import CollectionGroupRunner, FullSync
lazy from overture.services.sync.staging import StagedListing
lazy from overture.services.sync.tmdb_enrichment import TmdbEnrichment
lazy from overture.utils.errors import OvertureError
lazy from overture.utils.locks import KeyedLock
lazy from tests.helpers.asset_run_helpers import enable_catalog
lazy from tests.helpers.factories import (
    MP3,
    catalog_entry,
    theme_file_hash,
)
lazy from tests.helpers.media_servers import (
    TEST_SERVER,
    TEST_SERVER_ID,
    copy_ids,
    served_item,
)
lazy from tests.helpers.publishers import NullEventPublisher
lazy from tests.helpers.runtime_helpers import (
    JobProbe,
    NoopProviderRegistry,
    NoTmdbFacts,
    RecordingPublisher,
    idle_downloads,
    make_local_assets,
    server_sections,
    unused,
)
lazy from tests.helpers.schedules import saved_schedule
lazy from tests.helpers.sync_helpers import (
    NoCollections,
    NoGroups,
    RecordedReport,
    make_reconciler,
    sync_full,
)
lazy from tests.helpers.waits import HANG_GUARD, waits_for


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

    themes = None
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
        self.collections = Listing(self)

    async def list_collections(self) -> list[ServerCollection]:
        """The server's collections: none unless a test lists some."""
        return []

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


@pytest.fixture
def engine_of(
    app_config: Settings, database: Database, tmp_path: Path
) -> Callable[..., SyncEngine]:
    return partial(
        make_engine, app_config=app_config, database=database, config_dir=tmp_path
    )


async def test_staged_listing_rejects_duplicate_ids_across_pages(
    tmp_path: Path,
) -> None:
    item = normalized_items()[0]
    async with StagedListing.at(tmp_path / "provider.sqlite") as listing:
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
    async with StagedListing.at(tmp_path / "provider.sqlite") as listing:
        with pytest.raises(MediaServerError, match="too many seasons"):
            await listing.append([show])
        assert await listing.count() == 0


async def test_staged_listing_closes_when_cancelled_while_opening(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    closed: list[bool] = []
    opened = asyncio.Event()
    release = threading.Event()
    loop = asyncio.get_running_loop()

    class Slow(sqlite3.Connection):
        @override
        def executescript(self, sql_script: str, /) -> sqlite3.Cursor:
            loop.call_soon_threadsafe(opened.set)
            release.wait()
            return super().executescript(sql_script)

        @override
        def close(self) -> None:
            closed.append(True)
            super().close()

    connect = partial(sqlite3.connect, factory=Slow)
    monkeypatch.setattr("overture.services.sync.staging.sqlite3.connect", connect)

    async def stage() -> None:
        async with StagedListing.at(tmp_path / "provider.sqlite"):
            raise AssertionError("Cancelled listing must not be entered")

    task = asyncio.create_task(stage())
    try:
        await asyncio.wait_for(opened.wait(), 2)
        task.cancel()
    finally:
        release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert closed == [True]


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
    reconciler = make_reconciler(app_config, database)

    await sync_full(reconciler, [rematched])

    async with database.read_session() as session:
        [item] = (await session.exec(select(MediaItem))).all()
    # The old match's IMDb ID and TMDB facts go; TMDB refills them.
    assert (item.tmdb_id, item.imdb_id) == (222, None)
    assert (item.tmdb_checked_id, item.original_language) == (None, None)


async def test_a_changed_sort_title_is_reported_as_a_change(
    *, app_config: Settings, database: Database
) -> None:
    reconciler = make_reconciler(app_config, database)
    movie = normalized_items()[0]
    await sync_full(reconciler, [movie])

    _, report = await sync_full(reconciler, [replace(movie, sort_title="Other")])

    assert report[JobOutcome.UPDATED] == 1


async def test_a_server_item_that_becomes_another_title_leaves_the_one_it_was(
    *, app_config: Settings, database: Database
) -> None:
    """A server can keep an item's ID while its folder and its IDs both change."""
    async with database.write_session() as session:
        session.add(
            served_item(
                id=1,
                media_type=MediaType.MOVIE,
                title="Before",
                tmdb_id=111,
                folder_path="/movies/Before",
                server_item_id="server-42",
            )
        )
    reconciler = make_reconciler(app_config, database)
    after = replace(
        normalized_items()[0], guids={"tmdb": "222"}, folder_path="/movies/After"
    )

    for expected in (JobOutcome.ADDED, JobOutcome.UNCHANGED):
        _, report = await sync_full(reconciler, [after])
        assert (report[JobOutcome.ERROR], report[expected]) == (0, 1)

    async with database.read_session() as session:
        titles = {
            item.tmdb_id: item for item in (await session.exec(select(MediaItem))).all()
        }
        [copy] = (await session.exec(select(MediaItemCopy))).all()
    assert (copy.server_item_id, copy.media_item_id) == ("server-42", titles[222].id)
    assert titles[111].server_removed_at is not None
    assert titles[222].server_removed_at is None


async def test_one_sync_completes_and_unmonitors_a_title_overturedb_has_no_theme_for(
    *,
    app_config: Settings,
    database: Database,
) -> None:
    async with database.write_session() as session:
        await enable_catalog(session)
        settings = await get_app_settings(session)
        settings.auto_unmonitor = AutoUnmonitor.THEME
        session.add(settings)
        session.add(catalog_entry(tmdb_id=42, no_theme=True))
    reconciler = make_reconciler(app_config, database)

    await sync_full(reconciler, normalized_items())

    async with database.read_session() as session:
        item = (await session.exec(select(MediaItem))).one()
    theme = read_asset(item, ServerAsset.THEME)
    assert (theme.needed, theme.status) == (False, AssetStatus.COMPLETE)
    assert item.monitored is False


async def test_listed_sync_skips_rows_it_already_claimed(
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
                folder_path="/movies/Movie",
                server_item_id="old-server-id",
            )
        )
    # Two versions of a movie in one folder.
    first = replace(normalized_items()[0], folder_path="/movies/Movie")
    second = replace(first, id="server-43")
    reconciler = make_reconciler(app_config, database)

    _, report = await sync_full(reconciler, [first, second])

    assert (report[JobOutcome.ERROR], report.done) == (0, 2)
    async with database.read_session() as session:
        ids = await copy_ids(session)
    assert sorted(ids.items()) == [
        (1, "server-42"),
        (2, "server-43"),
    ]


async def test_an_item_a_poll_lists_twice_stays_one_title(
    *, app_config: Settings, database: Database
) -> None:
    [movie] = normalized_items()
    reconciler = make_reconciler(app_config, database)
    await sync_full(reconciler, [movie])
    report = RecordedReport()

    await reconciler.reconcile([movie, movie], ServerRun(TEST_SERVER_ID, report))

    assert report[JobOutcome.UNCHANGED] == 2
    async with database.read_session() as session:
        assert len((await session.exec(select(MediaItem))).all()) == 1


async def test_sync_records_the_versions_of_the_images_each_copy_shows(
    *,
    app_config: Settings,
    database: Database,
) -> None:
    poster = "https://jellyfin.test/Items/server-42/Images/Primary?tag=a"
    item = replace(normalized_items()[0], poster_url=poster, background_url=None)
    reconciler = make_reconciler(app_config, database)

    await sync_full(reconciler, [item], report=RecordedReport())

    async with database.read_session() as session:
        (copy,) = (await session.exec(select(MediaItemCopy))).all()
    # Named by a version, never the server's link; none where it shows none.
    assert (copy.poster_version, copy.background_version) == (
        image_version(poster),
        None,
    )


async def test_sync_stamps_items_and_only_a_poll_announces_them(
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
    reconciler = make_reconciler(app_config, database, publisher=publisher)
    async with StagedListing.at(tmp_path / "provider.sqlite") as listing:
        await listing.append([unchanged, changed])
        report = RecordedReport()
        await reconciler.sync_staged(
            listing, ServerRun(TEST_SERVER_ID, report), library_ids=None
        )

    assert (report[JobOutcome.UNCHANGED], report[JobOutcome.UPDATED]) == (1, 1)
    async with database.read_session() as session:
        items = (await session.exec(select(MediaItem))).all()
    assert all(item.last_synced_at for item in items)
    assert publisher.events == []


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
        async def sync_staged(self, *_args: Any, **_kwargs: Any) -> None:
            raise AssertionError("Partial provider listing reached reconciliation")

    probe = JobProbe(JobKind.SYNC, database)
    await probe.run(
        full_sync(PartialProvider(), config_dir=tmp_path, reconciler=Reconciler()).run,
        SyncRunRequest(),
    )
    assert probe.names()[-1] == "sync.failed"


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
        run: ServerRun,
        *,
        library_ids: list[str] | None,
    ) -> None:
        rows = await listing.batch(0)
        assert [item for _, item in rows] == normalized_items()
        assert library_ids == ["1:1"]
        await run.report(JobOutcome.ADDED, "One", "pulled")
        await run.report(JobOutcome.UNCHANGED, "Two", "checked")
        run.created.append(42)

    @override
    async def reconcile(self, server_items: list[ServerItem], run: ServerRun) -> None:
        raise AssertionError("A full sync stages its items")


def full_sync(
    servers: FakeProvider | ProviderRegistry | None,
    *,
    config_dir: Path,
    reconciler: LibraryReconciler | None = None,
    enrichment: TmdbEnrichment | None = None,
    collections: CollectionSync | None = None,
    groups: CollectionGroupRunner | None = None,
) -> FullSync:
    """A full sync of *servers* storing, reading and syncing nothing unless given."""
    return FullSync(
        provider_registry=servers
        if isinstance(servers, ProviderRegistry)
        else NoopProviderRegistry(servers),
        reconciler=reconciler or FakeReconciler(),
        enrichment=enrichment or NoTmdbFacts(),
        collections=collections or NoCollections(),
        groups=groups or NoGroups(),
        config_dir=config_dir,
    )


def unused_report(_waiting_for: str | None) -> None:
    """Take what a scheduled run waits for."""


def make_engine(
    provider: FakeProvider | None = None,
    publisher: NullEventPublisher | None = None,
    *,
    tmdb_client: TMDBClient | None = None,
    local_assets: LocalAssets | None = None,
    app_config: Settings,
    database: Database,
    config_dir: Path,
) -> SyncEngine:
    return SyncEngine(
        tmdb_client=tmdb_client or unused(TMDBClient),
        config_dir=config_dir,
        downloads=idle_downloads(),
        asset_locks=KeyedLock[int | str](),
        provider_registry=NoopProviderRegistry(provider),
        publisher=publisher or NullEventPublisher(),
        jobs=Jobs(publisher or NullEventPublisher(), database=database),
        local_assets=local_assets or unused(LocalAssets),
        app_config=app_config,
        database=database,
        groups=NoGroups(),
        server_copies=unused(ServerCopies),
    )


async def test_a_full_sync_schedule_waits_for_a_busy_slot(
    engine_of: Callable[..., SyncEngine], monkeypatch: pytest.MonkeyPatch
) -> None:
    publisher = RecordingPublisher()
    engine = engine_of(publisher=publisher)
    order: list[str] = []
    release = asyncio.Event()

    async def manual(_context: ManagedJob) -> None:
        order.append("manual")
        await release.wait()

    async def run_scheduled(_context: ManagedJob) -> None:
        order.append("scheduled")

    def full_sync(_config: SyncScheduleConfig) -> Callable[..., Any]:
        return run_scheduled

    monkeypatch.setattr(engine, "_full_sync", full_sync)
    waits: list[str | None] = []

    def report(waiting_for: str | None) -> None:
        waits.append(waiting_for)
        if waiting_for is not None:
            assert "scheduled" not in order
            release.set()

    assert engine.jobs[JobKind.SYNC].start(manual)
    async with asyncio.timeout(HANG_GUARD):
        await engine.run_schedule(FULL_SYNC, report, None)

    assert waits == [JobKind.SYNC.label, None]
    assert order == ["manual", "scheduled"]


async def test_run_sync_broadcasts_progress_and_saves_completed_snapshot(
    tmp_path: Path,
    database: Database,
) -> None:
    """run_sync drives its lifecycle through the managed job context."""
    provider = FakeProvider()
    probe = JobProbe(JobKind.SYNC, database)

    await probe.run(
        full_sync(provider, config_dir=tmp_path).run,
        SyncRunRequest(library_ids=["1:1"]),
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
    last_payload = terminal.model_dump(mode="json")
    assert last_payload["done"] == 2
    assert last_payload["log_targets"] == {
        JobOutcome.STARTED: 1,
        JobOutcome.ADDED: 1,
        JobOutcome.UNCHANGED: 1,
    }
    assert last_payload["finished_at"]
    assert last_payload["status"] == "completed"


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
        run: ServerRun,
        *,
        library_ids: list[str] | None,
    ) -> None:
        """Store nothing."""


async def test_run_sync_starts_no_second_sync_while_one_runs(
    engine_of: Callable[..., SyncEngine], monkeypatch: pytest.MonkeyPatch
) -> None:
    engine = engine_of(FakeProvider())
    release = asyncio.Event()

    async def slow_sync(
        _self: FullSync, _context: ManagedJob, _body: SyncRunRequest
    ) -> None:
        await release.wait()

    monkeypatch.setattr(FullSync, "run", slow_sync)
    body = SyncRunRequest(library_ids=["1:1"])
    assert engine.run_sync(body).status is Status.STARTED
    assert engine.jobs[JobKind.SYNC].running is True
    assert engine.run_sync(body).status is Status.ALREADY_RUNNING

    release.set()
    task = engine.jobs[JobKind.SYNC].task
    if task is not None:
        await task
    await engine.jobs[JobKind.SYNC].wait_idle()
    assert engine.jobs[JobKind.SYNC].running is False


@pytest.mark.parametrize("phase", ["collection listing", "TMDB lookup"])
async def test_full_sync_stop_interrupts_collection_requests_and_frees_the_slot(
    engine_of: Callable[..., SyncEngine],
    phase: str,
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
    engine = engine_of(
        Provider(),
        publisher,
        tmdb_client=Tmdb(),
        local_assets=make_local_assets(app_config=app_config, database=database),
    )
    engine.run_sync(SyncRunRequest())
    await asyncio.wait_for(entered.wait(), 3)
    assert engine.jobs[JobKind.SYNC].stop()
    await asyncio.wait_for(engine.jobs[JobKind.SYNC].wait_idle(), 2)
    assert cancelled.is_set()
    assert not engine.jobs[JobKind.SYNC].running
    terminal = [
        name
        for name, _ in publisher.events
        if name in {"sync.completed", "sync.failed", "sync.stopped"}
    ]
    assert terminal == ["sync.stopped"]


@pytest.mark.parametrize("failure", [None, "fetch", "server", "reconcile", "partial"])
async def test_incremental_sync_forwards_items_and_preserves_failed_checkpoints(
    engine_of: Callable[..., SyncEngine],
    monkeypatch: pytest.MonkeyPatch,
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
            if failure == "fetch":
                raise OSError("provider enumeration failed")
            if failure == "server":
                raise MediaServerError("Plex stopped answering")
            yield items

    engine = engine_of(Provider())

    async def recent(server_items: list[ServerItem], run: ServerRun) -> None:
        assert server_items is items
        reconciled.append(server_items)
        if failure == "reconcile":
            raise OSError("outer reconciliation failed")
        await run.report(JobOutcome.ADDED, "Ten", "new library item", count=2)
        await run.report(JobOutcome.UNCHANGED, "Eleven", "matches")
        if failure == "partial":
            await run.report(JobOutcome.ERROR, "Twelve", "disk unavailable")
        run.created.extend([10, 12])
        run.claimed.add(11)

    async def downloads(item_ids: list[int], **kwargs: Any) -> Counter[JobOutcome]:
        assert kwargs["database"] is database
        assert kwargs["downloads"] is engine.downloads
        assert kwargs["include_art"] is True
        assert kwargs["theme_order"] == "off"
        queued.append(item_ids)
        return Counter({JobOutcome.QUEUED: 1})

    read: list[list[int]] = []
    announced: list[list[int]] = []

    async def read_new(_enrichment: TmdbEnrichment, item_ids: list[int]) -> int:
        read.append(item_ids)
        return len(item_ids)

    async def announce(
        item_ids: Collection[int], *_args: object, **_options: object
    ) -> None:
        announced.append(list(item_ids))

    monkeypatch.setattr(module, "emit_library_items_upserted", announce)
    monkeypatch.setattr(engine.reconciler, "reconcile", recent)
    monkeypatch.setattr(module, "queue_overturedb_downloads_for_items", downloads)
    monkeypatch.setattr(TmdbEnrichment, "read_new", read_new)
    schedule = saved_schedule(
        ScheduleKind.SYNC,
        SyncScheduleConfig(
            mode="incremental", library_ids=["1:movies"], download_overturedb_art=True
        ),
        {"checkpoints": {"1": checkpoint.isoformat()}},
    )
    polled: ScheduleRunResult | None = None
    with (
        pytest.raises(OvertureError, match="Incremental sync of Plex failed")
        if failure in {"fetch", "reconcile"}
        else contextlib.nullcontext()
    ):
        polled = await engine.run_schedule(schedule, unused_report, None)

    assert bool(reconciled) is (failure not in {"fetch", "server"})
    assert queued == ([[10, 12]] if failure in {None, "partial"} else [])
    # New titles get their TMDB facts in the poll that found them.
    # An unreachable server added nothing, and leaves the other servers' polls alone.
    expected: dict[str | None, list[list[int]]] = {
        None: [[10, 12]],
        "partial": [[10, 12]],
        "server": [[]],
    }
    assert read == expected.get(failure, [])
    # What was stored reaches open pages, then the facts of the new titles.
    assert announced == ([[11], [10, 12]] if failure in {None, "partial"} else [])
    if failure is None:
        assert polled is not None
        assert polled.state == _polled_until(now)
        assert polled.summary.duration_seconds is not None
        assert polled.summary.counts == {"added": 2, "queued": 1}
        assert not polled.summary.failed
    else:
        assert polled is None or polled.state is None


def _polled_until(moment: datetime) -> dict[str, Any]:
    """The state a schedule whose only server was polled up to *moment* keeps."""
    return IncrementalSyncState(checkpoints={1: moment}).model_dump(mode="json")


FULL_SYNC = saved_schedule(ScheduleKind.SYNC, SyncScheduleConfig())
NEW_MEDIA = saved_schedule(ScheduleKind.SYNC, SyncScheduleConfig(mode="incremental"))


async def test_first_incremental_poll_only_sets_the_checkpoint(
    engine_of: Callable[..., SyncEngine],
    monkeypatch: pytest.MonkeyPatch,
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

    engine = engine_of(Provider())

    polled = await engine.run_schedule(NEW_MEDIA, unused_report, None)

    assert polled.state == _polled_until(now)
    assert polled.summary.counts == {}


async def test_a_poll_is_no_sync_run_and_keeps_the_last_ones_result(
    engine_of: Callable[..., SyncEngine],
    monkeypatch: pytest.MonkeyPatch,
    database: Database,
) -> None:
    async def manual_sync(
        _self: FullSync, _job: ManagedJob, _body: SyncRunRequest
    ) -> None:
        return None

    monkeypatch.setattr(FullSync, "run", manual_sync)
    publisher = RecordingPublisher()
    engine = engine_of(FakeProvider(), publisher)
    engine.run_sync(SyncRunRequest(library_ids=["1:1"]))
    await engine.jobs[JobKind.SYNC].wait_idle()
    result = engine.jobs[JobKind.SYNC].final
    published = len(publisher.events)

    await engine.run_schedule(NEW_MEDIA, unused_report, None)

    assert len(publisher.events) == published
    assert result is not None
    assert engine.jobs[JobKind.SYNC].final is result
    assert JobKind.SYNC in await job_results.latest_runs(database)


async def test_a_full_sync_waits_for_a_poll_and_a_poll_for_a_full_sync(
    engine_of: Callable[..., SyncEngine],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    publisher = RecordingPublisher()
    engine = engine_of(FakeProvider(), publisher)
    order: list[str] = []
    polling, polled = asyncio.Event(), asyncio.Event()
    syncing, synced = asyncio.Event(), asyncio.Event()

    async def poll(*_args: object) -> tuple[None, ScheduleRunSummary]:
        order.append("poll")
        polling.set()
        await polled.wait()
        return None, ScheduleRunSummary(duration_seconds=0, counts={}, failed=False)

    async def enrich(*_args: object, **_kwargs: object) -> int:
        order.append("sync")
        syncing.set()
        await synced.wait()
        return 0

    waits: list[str | None] = []

    async def started() -> bool:
        return "sync.started" in publisher.names()

    monkeypatch.setattr(engine, "_poll_new_media", poll)
    monkeypatch.setattr(TmdbEnrichment, "run", enrich)
    async with asyncio.timeout(HANG_GUARD), asyncio.TaskGroup() as polls:
        polls.create_task(engine.run_schedule(NEW_MEDIA, waits.append, None))
        await polling.wait()
        engine.run_sync(SyncRunRequest(include_collections=False))
        await publisher.wait_until(started)
        polled.set()
        await syncing.wait()
        polls.create_task(engine.run_schedule(NEW_MEDIA, waits.append, None))
        await asyncio.sleep(0)
        assert order == ["poll", "sync"]
        synced.set()

    assert waits == [None, JobKind.SYNC.label, None]
    assert order == ["poll", "sync", "poll"]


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
            run: ServerRun,
            *,
            library_ids: list[str] | None,
        ) -> None:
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
    await probe.run(
        full_sync(
            Registry(Provider()), config_dir=tmp_path, reconciler=Reconciler()
        ).run,
        SyncRunRequest(library_ids=["1:1"]),
    )
    terminal = probe.terminal()
    payload = terminal.model_dump(mode="json")
    assert terminal.status is LifecycleStatus.FAILED
    assert payload["log_targets"].get("Error", 0) == 1
    assert payload["error"]
    ended = {"sync.completed", "sync.stopped", "sync.failed"}
    assert [name for name in probe.names() if name in ended] == ["sync.failed"]


@pytest.mark.parametrize("fetch_fails", [False, True])
async def test_full_engine_reconciles_normalized_items_only_after_successful_fetch(
    engine_of: Callable[..., SyncEngine],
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
    engine = engine_of(
        Provider(),
        publisher,
        local_assets=make_local_assets(
            app_config=app_config, database=database, image_workers=image_workers
        ),
    )
    try:
        engine.run_sync(SyncRunRequest(library_ids=["1:1"]))
        task = engine.jobs[JobKind.SYNC].task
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
            assert all(not name.startswith("library.") for name, _ in publisher.events)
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
    await probe.run(
        full_sync(
            provider, config_dir=tmp_path, enrichment=facts, collections=collections
        ).run,
        SyncRunRequest(
            library_ids=["1:1"], items=items, include_collections=include_collections
        ),
    )
    # Without items, only the collections are synced.
    assert provider.calls == ([{"library_ids": ["1:1"]}] if items else [])
    assert collections.called is include_collections
    # Criteria test TMDB facts, so every target reads them for its libraries.
    assert facts.library_ids == [["1:1"]]
    assert probe.names()[-1] == "sync.completed"


async def test_only_a_full_sync_its_cron_starts_names_its_schedule(
    engine_of: Callable[..., SyncEngine],
) -> None:
    publisher = RecordingPublisher()
    engine = engine_of(FakeProvider(), publisher)

    await engine.run_schedule(FULL_SYNC, unused_report, "Nightly")
    await engine.run_schedule(FULL_SYNC, unused_report, None)

    by_cron, by_hand = [
        payload for event, payload in publisher.events if event == "sync.completed"
    ]
    assert by_cron["schedule"] == "Nightly"
    # Run now runs the schedule's settings, but a person started it.
    assert by_hand["schedule"] is None


async def test_a_scheduled_full_sync_names_its_schedule_and_retires_even_errors(
    engine_of: Callable[..., SyncEngine],
    monkeypatch: pytest.MonkeyPatch,
    *,
    database: Database,
) -> None:
    async def refused(*_args: object, **_options: object) -> dict[str, str]:
        raise MediaServerError("Plex refused")

    monkeypatch.setattr(reconciler_module, "resolve_provider_art_urls", refused)
    publisher = RecordingPublisher()
    engine = engine_of(FakeProvider(), publisher)

    ran = await engine.run_schedule(FULL_SYNC, unused_report, None)

    [payload] = [
        payload for event, payload in publisher.events if event == "sync.completed"
    ]
    assert payload["log_targets"].get("Error", 0)
    # Its schedule records the errors, so even this result leaves the Sync tab.
    assert engine.jobs[JobKind.SYNC].final is None
    assert JobKind.SYNC not in await job_results.latest_runs(database)
    assert not ran.summary.failed


async def test_a_clean_scheduled_full_sync_clears_its_own_result(
    engine_of: Callable[..., SyncEngine],
    monkeypatch: pytest.MonkeyPatch,
    database: Database,
) -> None:
    async def clean_sync(
        _self: FullSync, job: ManagedJob, _body: SyncRunRequest
    ) -> None:
        await job.report(JobOutcome.ADDED, "Movie", "new")

    monkeypatch.setattr(FullSync, "run", clean_sync)
    publisher = RecordingPublisher()
    engine = engine_of(FakeProvider(), publisher)

    ran = await engine.run_schedule(FULL_SYNC, unused_report, None)

    assert engine.jobs[JobKind.SYNC].final is None
    [cleared] = [
        payload
        for event, payload in publisher.events
        if event == "job.snapshot.cleared"
    ]
    assert cleared["kind"] == JobKind.SYNC
    assert JobKind.SYNC not in await job_results.latest_runs(database)
    assert ran.summary.counts == {"added": 1}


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
    await probe.run(
        full_sync(
            FakeProvider(),
            config_dir=tmp_path,
            collections=EveryCollection(),
            groups=groups,
        ).run,
        SyncRunRequest(
            library_ids=["1:1"],
            include_collections=False,
            collection_groups=["Sagas", "Gone"],
            collection_ids=[7, 9],
        ),
    )

    # Chosen collections sync whole, whatever libraries the run covers.
    assert (groups.synced, groups.collections) == ([("Sagas", ["1:1"])], [[7, 9]])
    assert probe.names()[-1] == "sync.completed"
    payload = probe.terminal().model_dump(mode="json")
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
    await probe.run(
        full_sync(
            FakeProvider(),
            config_dir=tmp_path,
            collections=ReadServer(),
            groups=Groups(),
        ).run,
        SyncRunRequest(items=False),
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

    await probe.run(full_sync(registry, config_dir=tmp_path).run, SyncRunRequest())

    assert probe.names()[-1] == "sync.failed"
    payload = probe.terminal().model_dump(mode="json")
    assert payload["error"] == "Plex is not answering"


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

        async def require_reachable(self) -> None:
            """Answer until it is asked for its items."""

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
        def providers(self) -> list[Any]:
            return [lead, failing]

    registry = TwoServers(lead)
    reconciled: list[int] = []
    read: list[list[int]] = []

    class Reconciler(FakeReconciler):
        @override
        async def sync_staged(
            self,
            listing: Any,
            run: ServerRun,
            *,
            library_ids: list[str] | None,
        ) -> None:
            reconciled.append(run.server_id)

    class Collections(CollectionSync):
        def __init__(self) -> None:
            pass

        @override
        async def run(
            self,
            job: ManagedJob,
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
    await probe.run(
        full_sync(
            registry,
            config_dir=tmp_path,
            reconciler=Reconciler(),
            collections=Collections(),
        ).run,
        SyncRunRequest(),
    )

    # The server that answered is synced; the other is reported and left as it was.
    assert reconciled == [TEST_SERVER_ID]
    assert read == [[TEST_SERVER_ID]]
    terminal = probe.terminal()
    assert terminal.status is LifecycleStatus.COMPLETED
    assert terminal.model_dump(mode="json")["log_targets"]["Error"] == 1


async def test_staged_listing_takes_empty_pages_and_refuses_nameless_items(
    tmp_path: Path,
) -> None:
    async with StagedListing.at(tmp_path / "provider.sqlite") as listing:
        await listing.append([])
        with pytest.raises(MediaServerError, match="missing item IDs"):
            await listing.append([replace(normalized_items()[0], id="")])
        assert await listing.count() == 0


async def test_staged_listing_that_cannot_open_has_nothing_to_close(
    tmp_path: Path,
) -> None:
    with pytest.raises(sqlite3.OperationalError):
        async with StagedListing.at(tmp_path / "missing" / "provider.sqlite"):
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


async def test_a_group_that_fails_leaves_the_next_to_sync(
    tmp_path: Path, database: Database
) -> None:
    def broken() -> None:
        raise MediaServerError("Plex refused")

    groups = Sagas(broken)
    probe = JobProbe(JobKind.SYNC, database)

    await probe.run(
        full_sync(QuietProvider(), config_dir=tmp_path, groups=groups).run,
        SyncRunRequest(items=False),
    )

    assert groups.synced == ["First", "Second"]
    terminal = probe.terminal()
    assert terminal.status is LifecycleStatus.COMPLETED
    assert terminal.model_dump(mode="json")["log_targets"]["Error"] == 2


async def test_no_group_is_synced_without_a_media_server(
    tmp_path: Path,
    database: Database,
) -> None:
    groups = Sagas()
    probe = JobProbe(JobKind.SYNC, database)

    await probe.run(
        full_sync(None, config_dir=tmp_path, groups=groups).run, SyncRunRequest()
    )

    assert groups.synced == []
    assert probe.names()[-1] == "sync.completed"


async def test_libraries_are_followed_once_every_item_was_seen(
    tmp_path: Path, *, database: Database
) -> None:
    probe = JobProbe(JobKind.SYNC, database)
    followed: list[int] = []

    class Moving(QuietReconciler):
        @override
        async def sync_staged(
            self,
            listing: Any,
            run: ServerRun,
            *,
            library_ids: list[str] | None,
        ) -> None:
            """Store nothing."""

        @override
        async def follow_moved_libraries(
            self, moves: Counter[tuple[str, MediaType, str]]
        ) -> list[tuple[str, str]]:
            followed.append(len(moves))
            return [("1:old", "1:new")]

    await probe.run(
        full_sync(QuietProvider(), config_dir=tmp_path, reconciler=Moving()).run,
        SyncRunRequest(),
    )

    assert followed == [0]
    assert probe.names()[-1] == "sync.completed"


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

    _, report = await sync_full(
        make_reconciler(app_config, database), normalized_items()
    )

    assert report[JobOutcome.ERROR] == 1
    assert "changed during reconciliation" in report.lines[0]


async def test_a_new_titles_folder_is_read_as_it_is_added(
    tmp_path: Path, *, app_config: Settings, database: Database
) -> None:
    (tmp_path / "theme.mp3").write_bytes(MP3)
    item = replace(normalized_items()[0], folder_path=str(tmp_path))

    _, report = await sync_full(make_reconciler(app_config, database), [item])

    assert report[JobOutcome.ADDED] == 1
    async with database.read_session() as session:
        [row] = (await session.exec(select(MediaItem))).all()
    assert theme_file_hash(row) is not None


async def test_a_title_whose_files_cannot_be_read_is_reported_beside_the_others(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    app_config: Settings,
    database: Database,
) -> None:
    movies: list[ServerItem] = []
    for name in ("first", "broken", "last"):
        (tmp_path / name).mkdir()
        (tmp_path / name / "theme.mp3").write_bytes(MP3)
        movies.append(
            replace(
                normalized_items()[0],
                id=name,
                title=name,
                guids={},
                folder_path=str(tmp_path / name),
            )
        )
    reconciler = make_reconciler(app_config, database)
    await sync_full(reconciler, movies)
    (tmp_path / "last" / "theme.mp3").unlink()
    read = reconciler.local_assets.refresh_rows

    async def refresh_rows(item: MediaItem, *args: Any) -> bool:
        if item.title == "broken":
            raise OSError("The disk is gone")
        return await read(item, *args)

    monkeypatch.setattr(reconciler.local_assets, "refresh_rows", refresh_rows)

    run, report = await sync_full(reconciler, movies)

    assert len(run.claimed) == 3
    assert [
        (title in line, reason in line)
        for line, title, reason in zip(
            report.lines,
            ("first", "broken", "last"),
            ("matches the media server", "The disk is gone", "changed: local files"),
            strict=True,
        )
    ] == [(True, True)] * 3


async def test_a_new_policy_unmonitors_a_complete_title_its_server_lists_unchanged(
    *, app_config: Settings, database: Database
) -> None:
    reconciler = make_reconciler(app_config, database)
    async with database.write_session() as session:
        await enable_catalog(session)
        session.add(catalog_entry(tmdb_id=42, no_theme=True))
    await sync_full(reconciler, normalized_items())
    async with database.write_session() as session:
        settings = await get_app_settings(session)
        settings.auto_unmonitor = AutoUnmonitor.THEME
        session.add(settings)

    for outcome in (JobOutcome.UPDATED, JobOutcome.UNCHANGED):
        _, report = await sync_full(reconciler, normalized_items())
        assert report[outcome] == 1

    async with database.read_session() as session:
        item = (await session.exec(select(MediaItem))).one()
    assert item.monitored is False


async def test_every_page_of_a_listing_is_stored_and_what_it_leaves_out_is_removed(
    monkeypatch: pytest.MonkeyPatch, *, app_config: Settings, database: Database
) -> None:
    for reader in (reconciler_module, staging_module):
        monkeypatch.setattr(reader, "PAGE_SIZE", 2)
    movie = normalized_items()[0]
    movies = [
        replace(movie, id=f"m{number}", title=f"Movie {number}", guids={})
        for number in range(1, 6)
    ]
    reconciler = make_reconciler(app_config, database)

    run, report = await sync_full(reconciler, movies)

    assert (report[JobOutcome.ADDED], len(run.claimed)) == (5, 5)
    assert sorted(run.created) == sorted(run.claimed)

    _, report = await sync_full(reconciler, movies[:1])

    assert (report[JobOutcome.UNCHANGED], report[JobOutcome.REMOVED]) == (1, 4)
    # Only what the server lists counts towards the run's total.
    assert report.done == 1


async def test_collections_follow_most_of_a_librarys_titles_out_of_it(
    *, app_config: Settings, database: Database
) -> None:
    movie = normalized_items()[0]
    movies = [
        replace(movie, id=f"m{number}", title=f"Movie {number}", guids={})
        for number in range(1, 4)
    ]
    reconciler = make_reconciler(app_config, database)
    await sync_full(reconciler, movies)
    split = [
        replace(movies[0], library_id="1:lib-1"),
        *(replace(item, library_id="1:movies") for item in movies[1:]),
    ]

    run, _ = await sync_full(reconciler, split)

    assert run.moves == {
        ("1:1", MediaType.MOVIE, "1:lib-1"): 1,
        ("1:1", MediaType.MOVIE, "1:movies"): 2,
    }
    # Libraries that are still listed, or left for one that is not, stay
    # where they are and keep no other from following.
    moves = Counter(
        {
            ("1:lib-1", MediaType.MOVIE, "1:movies"): 1,
            ("1:gone", MediaType.MOVIE, "1:unknown"): 1,
        }
    )
    moves.update(run.moves)
    assert await reconciler.follow_moved_libraries(moves) == [("1:1", "1:movies")]


async def test_collections_stay_in_a_library_no_one_replaces(
    *, app_config: Settings, database: Database
) -> None:
    reconciler = make_reconciler(app_config, database)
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


@pytest.mark.parametrize("known", [True, False])
async def test_a_sync_waits_for_work_on_the_title_it_stores(
    *, tmp_path: Path, app_config: Settings, database: Database, known: bool
) -> None:
    """A title it adds can be worked on as soon as it is stored."""
    [listed] = normalized_items()
    if known:
        async with database.write_session() as session:
            session.add(
                served_item(
                    id=1,
                    media_type=MediaType.MOVIE,
                    title="Movie",
                    server_item_id=listed.id,
                )
            )
    locks = KeyedLock[int | str]()
    reconciler = make_reconciler(app_config, database, asset_locks=locks)
    syncing = sync_full(reconciler, [replace(listed, folder_path=str(tmp_path))])

    _, report = await waits_for(locks, 1, syncing)

    assert report[JobOutcome.ERROR] == 0
