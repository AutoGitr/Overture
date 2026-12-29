"""Run a full library sync over an in-memory listing, as the sync runner does."""

lazy import tempfile
lazy from dataclasses import dataclass, field
lazy from pathlib import Path
lazy from typing import override

lazy from overture.config import Settings
lazy from overture.db.session import Database
lazy from overture.domain import (
    JobOutcome,
)
lazy from overture.jobs.progress_log import OutcomeCounts, Report, log_entry
lazy from overture.media_servers.adapters import (
    ServerItem,
)
lazy from overture.schemas.job_log import LogServer
lazy from overture.services.downloads.queue import DownloadQueue
lazy from overture.services.sync.collection_sync import CollectionSync
lazy from overture.services.sync.reconciler import (
    LibraryReconciler,
    ServerRun,
)
lazy from overture.services.sync.runner import CollectionGroupRunner
lazy from overture.services.sync.staging import StagedListing
lazy from overture.utils.locks import KeyedLock
lazy from overture.ws.events import EventPublisher
lazy from tests.helpers.media_servers import (
    TEST_SERVER_ID,
)
lazy from tests.helpers.publishers import NullEventPublisher
lazy from tests.helpers.runtime_helpers import (
    idle_downloads,
    make_local_assets,
    server_sections,
)


@dataclass(slots=True)
class RecordedReport:
    """A :class:`~overture.jobs.progress_log.Report` keeping what a run would log."""

    lines: list[str] = field(default_factory=list[str])
    counts: OutcomeCounts = field(default_factory=OutcomeCounts)
    #: Targets reported as finished, as a run's ``done``.
    done: int = 0

    async def __call__(
        self,
        outcome: JobOutcome,
        target: str,
        reason: str,
        /,
        *,
        count: int = 1,
        finished: bool = True,
        server: LogServer | None = None,
    ) -> None:
        entry = log_entry(outcome, target, reason, server=server, count=count)
        self.counts.add(entry)
        self.lines.append(entry.format())
        self.done += count if finished else 0

    def __getitem__(self, outcome: JobOutcome) -> int:
        """Return the targets reported with *outcome*."""
        return self.counts.targets[outcome]


def make_reconciler(
    app_config: Settings,
    database: Database,
    *,
    publisher: EventPublisher | None = None,
    downloads: DownloadQueue | None = None,
    asset_locks: KeyedLock[int | str] | None = None,
) -> LibraryReconciler:
    """A reconciler with real collaborators, quiet and idle unless given."""
    local_assets = make_local_assets(app_config=app_config, database=database)
    return LibraryReconciler(
        publisher=publisher or NullEventPublisher(),
        local_assets=local_assets,
        downloads=downloads or idle_downloads(),
        asset_locks=asset_locks or KeyedLock(),
        app_config=app_config,
        database=database,
    )


async def sync_full(
    reconciler: LibraryReconciler,
    server_items: list[ServerItem],
    *,
    library_ids: list[str] | None = None,
    report: RecordedReport | None = None,
) -> tuple[ServerRun, RecordedReport]:
    """Stage *server_items* as one complete listing and reconcile it.

    The server lists the libraries its items are filed under. Items missing
    from the listing are marked removed, within *library_ids* when given,
    exactly as after a full sync. Returns what it did and what it reported.
    """
    report = report if report is not None else RecordedReport()
    await reconciler.record_libraries(TEST_SERVER_ID, server_sections(server_items))
    with tempfile.TemporaryDirectory() as directory:
        async with StagedListing.at(Path(directory) / "provider.sqlite") as listing:
            await listing.append(server_items)
            run = ServerRun(TEST_SERVER_ID, report)
            await reconciler.sync_staged(listing, run, library_ids=library_ids)
    return run, report


class NoCollections(CollectionSync):
    def __init__(self) -> None:
        pass

    @override
    async def run(self, *_args: object, **_kwargs: object) -> None:
        return None


class NoGroups(CollectionGroupRunner):
    """A server whose Overture holds no collection groups yet."""

    @override
    async def names(self) -> list[str]:
        return []

    @override
    async def sync(
        self, name: str, report: Report, *, library_ids: list[str] | None = None
    ) -> None:
        raise AssertionError("There are no groups to sync")

    @override
    async def sync_collections(self, collection_ids: list[int], report: Report) -> None:
        raise AssertionError("There are no collections to sync")
