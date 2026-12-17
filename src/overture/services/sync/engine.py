"""SyncEngine - synchronises media library with the configured Media Server."""

lazy import logging
lazy import time
lazy from collections.abc import Callable, Coroutine
lazy from dataclasses import dataclass, field
lazy from datetime import datetime, timedelta
lazy from pathlib import Path
lazy from typing import Any

lazy from overture.config import Settings
lazy from overture.db.session import Database
lazy from overture.domain import JobKind, JobOutcome, LifecycleStatus, ScheduleKind
lazy from overture.integrations.tmdb import TMDBClient
lazy from overture.jobs.gate import LibraryGate, WaitReporter
lazy from overture.jobs.lifecycle import ManagedJobLifecycle
lazy from overture.jobs.progress_log import OutcomeCounts
lazy from overture.jobs.runner import JobContext
lazy from overture.jobs.slot import ManagedBackgroundJob
lazy from overture.media_servers.errors import MediaServerError
lazy from overture.media_servers.registry import Provider, ProviderRegistry
lazy from overture.schemas.common import StatusResponse
lazy from overture.schemas.schedules import ScheduleRunSummary
lazy from overture.schemas.sync import (
    IncrementalSyncState,
    SyncRunRequest,
    SyncScheduleConfig,
    SyncScheduleResponse,
)
lazy from overture.services.downloads.catalog import (
    QueuedDownloads,
    queue_overturedb_downloads_for_items,
)
lazy from overture.services.downloads.queue import DownloadQueue
lazy from overture.services.local_assets.service import LocalAssets
lazy from overture.services.schedules.named import (
    Attribution,
    NamedSchedule,
    NamedSchedules,
    ScheduleRunResult,
    job_run_summary,
)
lazy from overture.services.schedules.scheduler import SchedulerService
lazy from overture.services.servers.copies import ServerCopies
lazy from overture.services.sync.collection_sync import CollectionSync
lazy from overture.services.sync.reconciler import LibraryReconciler, ServerTurn
lazy from overture.services.sync.runner import CollectionGroupRunner
lazy from overture.services.sync.runner import run_sync as _run_sync
lazy from overture.services.sync.tmdb_enrichment import TmdbEnrichment
lazy from overture.services.sync.tmdb_seasons import TmdbSeasonSync
lazy from overture.utils.errors import OvertureError
lazy from overture.utils.failures import EXPECTED_ERRORS, failure_reason
lazy from overture.utils.locks import KeyedLock
lazy from overture.utils.time import format_duration, utc_now
lazy from overture.ws.events import EventPublisher

logger = logging.getLogger(__name__)

#: How far before its checkpoint a poll looks. Servers stamp changes by
#: their own clocks, which can run behind Overture's, and Plex by whole
#: seconds; reading a change again leaves its title as it is.
POLL_OVERLAP = timedelta(minutes=5)

#: The counters of a full sync, as its schedule shows them.
_FULL_SYNC_COUNTERS = frozendict(
    {
        JobOutcome.ADDED: "added",
        JobOutcome.UPDATED: "updated",
        JobOutcome.REMOVED: "removed",
        JobOutcome.ERROR: "failed",
    }
)


@dataclass(slots=True)
class _PollTally:
    """What an incremental poll did across every server."""

    counts: OutcomeCounts = field(default_factory=OutcomeCounts)
    created: list[int] = field(default_factory=list[int])
    queued: QueuedDownloads = field(default_factory=QueuedDownloads)
    unreachable: int = 0

    def errors(self) -> int:
        """Items that failed and downloads that failed to queue."""
        return self.counts.targets[JobOutcome.ERROR] + self.queued.errors

    def summary(self, duration: float) -> ScheduleRunSummary:
        """Log the poll, then sum it up for its schedule."""
        targets = self.counts.targets
        added, updated = targets[JobOutcome.ADDED], targets[JobOutcome.UPDATED]
        errors = self.errors() + self.unreachable
        # A poll that found nothing new is routine; one that changed the
        # library, queued downloads or hit errors is worth reading.
        logger.log(
            logging.INFO
            if added or updated or self.queued.total or errors
            else logging.DEBUG,
            "Incremental sync finished in %s - added %d, updated %d, unchanged %d, "
            "errors %d; queued %d artwork and %d theme downloads (%d failed to queue)",
            format_duration(duration),
            added,
            updated,
            targets[JobOutcome.UNCHANGED],
            targets[JobOutcome.ERROR],
            self.queued.art,
            self.queued.themes,
            self.queued.errors,
        )
        counts = {
            "added": len(self.created),
            "queued": self.queued.total,
            "failed": errors,
        }
        return ScheduleRunSummary(
            duration_seconds=round(duration, 2),
            counts={name: count for name, count in counts.items() if count},
            failed=bool(errors),
        )


class SyncEngine:
    """Owns the sync slot, its saved schedules, and full and incremental runs."""

    def __init__(
        self,
        *,
        downloads: DownloadQueue,
        asset_locks: KeyedLock[int | str],
        provider_registry: ProviderRegistry,
        scheduler: SchedulerService,
        publisher: EventPublisher,
        library_gate: LibraryGate,
        local_assets: LocalAssets,
        app_config: Settings,
        database: Database,
        config_dir: Path,
        tmdb_client: TMDBClient,
        groups: CollectionGroupRunner,
        server_copies: ServerCopies,
    ) -> None:
        """Initialize instance state."""
        self._groups = groups
        self._database = database
        self._config_dir = config_dir
        self._library_gate = library_gate
        self.downloads = downloads
        self._asset_locks = asset_locks
        self.provider_registry = provider_registry
        self._tmdb_seasons = TmdbSeasonSync(
            app_config=app_config,
            database=database,
            tmdb_client=tmdb_client,
            publisher=publisher,
        )
        self._enrichment = TmdbEnrichment(
            app_config=app_config, database=database, tmdb_client=tmdb_client
        )
        self._collections = CollectionSync(
            publisher=publisher,
            database=database,
            downloads=downloads,
            asset_locks=self._asset_locks,
            provider_registry=provider_registry,
            checks=server_copies,
        )
        self.reconciler = LibraryReconciler(
            publisher=publisher,
            local_assets=local_assets,
            downloads=downloads,
            app_config=app_config,
            database=database,
        )
        self.job = ManagedBackgroundJob(
            ManagedJobLifecycle(JobKind.SYNC), publisher, database=database
        )
        self.schedules = NamedSchedules(
            ScheduleKind.SYNC,
            config_model=SyncScheduleConfig,
            response_model=SyncScheduleResponse,
            run=self._run_schedule,
            scheduler=scheduler,
            publisher=publisher,
            app_config=app_config,
            database=database,
        )

    async def start(self) -> None:
        """Register the saved schedules."""
        await self.schedules.start()

    async def stop(self) -> None:
        """Stop scheduled runs and the running sync."""
        await self.schedules.stop()
        await self.job.shutdown()
        logger.debug("Sync stopped")

    async def _run_schedule(
        self,
        schedule: NamedSchedule[SyncScheduleConfig],
        report: WaitReporter,
        attribution: Attribution,
    ) -> ScheduleRunResult:
        """Run one saved schedule in the sync slot once the slot is free.

        A full sync also waits for Assets, Renamer and Audit to finish; polling
        only adds items, so it shares the library with them.
        """
        config = schedule.config
        if config.mode == "full":
            await self._library_gate.run(
                "sync",
                self.job,
                attribution(self._full_sync(config)),
                report=report,
            )
            final = self.job.final_snapshot
            summary = job_run_summary([final], _FULL_SYNC_COUNTERS)
            await self.job.retire_result(final)
            return ScheduleRunResult(summary)

        state = IncrementalSyncState.model_validate(schedule.state)
        polled: list[tuple[IncrementalSyncState | None, ScheduleRunSummary]] = []

        async def poll(context: JobContext) -> None:
            await context.publish_lifecycle(LifecycleStatus.STARTED, quiet=True)
            polled.append(await self._poll_new_media(config, state))
            await context.publish_lifecycle(
                LifecycleStatus.COMPLETED,
                {"finished_at": utc_now()},
                snapshot=True,
                quiet=True,
            )

        if self.job.running:
            report(self.job.name)
        await self.job.run_when_idle(poll, on_start=lambda _task: report(None))
        # Like any run it replaces the previous result, and as a scheduled one
        # it leaves none: its schedule reports what it did.
        await self.job.retire_result(self.job.final_snapshot)
        [(advanced, summary)] = polled
        return ScheduleRunResult(
            summary, None if advanced is None else advanced.model_dump(mode="json")
        )

    async def _poll_new_media(
        self, config: SyncScheduleConfig, state: IncrementalSyncState
    ) -> tuple[IncrementalSyncState | None, ScheduleRunSummary]:
        """Poll each server for newly added media without a full reconciliation.

        Each server is polled from its own checkpoint, which advances only
        when its poll went through without errors, so the next poll covers
        a failed window again. Returns the advanced state, or ``None`` when
        no checkpoint moved, and what the poll did.
        """
        server_order = self.provider_registry.server_ids()
        start_time = time.monotonic()
        tally = _PollTally()
        checkpoints = dict(state.checkpoints)
        for position, provider in enumerate(self.provider_registry.providers()):
            now = utc_now()
            since = state.checkpoints.get(provider.server_id)
            if since is None:
                logger.info(
                    "Incremental sync will look for media added to %s from %s",
                    provider.server.title,
                    now.isoformat(timespec="seconds"),
                )
                checkpoints[provider.server_id] = now
                continue
            turn = ServerTurn(provider.server_id, frozenset(server_order[:position]))
            if await self._poll_server(
                provider, since - POLL_OVERLAP, turn, config, tally
            ):
                checkpoints[provider.server_id] = now
        # New titles get their TMDB facts immediately, so criteria match them before
        # the next full sync.
        await self._enrichment.read_new(tally.created)
        summary = tally.summary(max(0.0, time.monotonic() - start_time))
        advanced = IncrementalSyncState(checkpoints=checkpoints)
        return (None if advanced == state else advanced), summary

    async def _poll_server(
        self,
        provider: Provider,
        since: datetime,
        turn: ServerTurn,
        config: SyncScheduleConfig,
        tally: _PollTally,
    ) -> bool:
        """Poll one server since *since*; whether it went through without errors."""
        logger.debug(
            "Incremental sync: checking %s for media added since %s",
            provider.server.title,
            since.isoformat(timespec="seconds"),
        )
        errors_before = tally.errors()
        try:
            await self.reconciler.record_libraries(
                provider.server_id, await provider.get_sections()
            )
            async for recent_items in provider.iter_items_since(
                since=since, library_ids=config.library_ids or None
            ):
                await self.reconciler.fill_deferred_credits(provider, recent_items)
                stats = await self.reconciler.sync_recent(
                    recent_items, turn, report=tally.counts.report
                )
                tally.created.extend(stats.created_item_ids)
                tally.queued += await queue_overturedb_downloads_for_items(
                    stats.created_item_ids,
                    include_art=config.download_overturedb_art,
                    theme_order=config.download_themes,
                    downloads=self.downloads,
                    asset_locks=self._asset_locks,
                    database=self._database,
                )
        except MediaServerError as exc:
            logger.warning(
                "Incremental sync skipped %s: %s", provider.server.title, exc
            )
            tally.unreachable += 1
            return False
        except EXPECTED_ERRORS as exc:
            raise OvertureError(
                f"Incremental sync of {provider.server.title} failed: "
                f"{failure_reason(exc)}"
            ) from exc
        return tally.errors() == errors_before

    def start_background_sync(self, body: SyncRunRequest | None = None) -> bool:
        """Start a full sync now, of every library unless *body* says otherwise.

        Returns False if the slot is busy.

        Raises:
            ConflictError: While Assets, Renamer or Audit is running.
        """
        return self._library_gate.start(
            "sync", self.job, self._full_sync(body or SyncRunRequest())
        )

    def _full_sync(
        self, body: SyncRunRequest | SyncScheduleConfig
    ) -> Callable[[JobContext], Coroutine[Any, Any, None]]:
        """Return the job body for one full sync; no libraries means every one."""
        return lambda context: _run_sync(
            context,
            library_ids=body.library_ids or None,
            items=body.items,
            include_collections=body.include_collections,
            collection_groups=body.collection_groups,
            collection_ids=body.collection_ids,
            provider_registry=self.provider_registry,
            reconciler=self.reconciler,
            config_dir=self._config_dir,
            tmdb_seasons=self._tmdb_seasons,
            enrichment=self._enrichment,
            collections=self._collections,
            groups=self._groups,
        )

    def run_sync(self, body: SyncRunRequest) -> StatusResponse:
        """Trigger a sync run."""
        return StatusResponse.start(started=self.start_background_sync(body))
