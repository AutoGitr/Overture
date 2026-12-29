"""SyncEngine - synchronises media library with the configured Media Server."""

lazy import asyncio
lazy import logging
lazy import time
lazy from collections import Counter
lazy from dataclasses import dataclass, field
lazy from datetime import datetime, timedelta
lazy from pathlib import Path

lazy from overture.config import Settings
lazy from overture.db.models.saved_schedule import SavedSchedule
lazy from overture.db.session import Database
lazy from overture.domain import JobKind, JobOutcome
lazy from overture.integrations.tmdb import TMDBClient
lazy from overture.jobs.progress_log import OutcomeCounts
lazy from overture.jobs.registry import Jobs, WaitReporter
lazy from overture.jobs.runner import JobBody, ManagedJob
lazy from overture.media_servers.errors import MediaServerError
lazy from overture.media_servers.registry import Provider, ProviderRegistry
lazy from overture.schemas.common import StatusResponse
lazy from overture.schemas.schedules import ScheduleRunSummary
lazy from overture.schemas.sync import (
    IncrementalSyncState,
    SyncRunRequest,
    SyncScheduleConfig,
)
lazy from overture.services.downloads.catalog import (
    queue_overturedb_downloads_for_items,
)
lazy from overture.services.downloads.queue import DownloadQueue
lazy from overture.services.items.library import emit_library_items_upserted
lazy from overture.services.local_assets.service import LocalAssets
lazy from overture.services.schedules.runs import ScheduleRunResult, job_run_summary
lazy from overture.services.servers.copies import ServerCopies
lazy from overture.services.sync.collection_sync import CollectionSync
lazy from overture.services.sync.reconciler import LibraryReconciler, ServerRun
lazy from overture.services.sync.runner import CollectionGroupRunner, FullSync
lazy from overture.services.sync.tmdb_enrichment import TmdbEnrichment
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
    #: The downloads queued, and the titles whose downloads could not be.
    queued: Counter[JobOutcome] = field(default_factory=Counter[JobOutcome])
    unreachable: int = 0

    def errors(self) -> int:
        """Items that failed and downloads that failed to queue."""
        return self.counts.targets[JobOutcome.ERROR] + self.queued[JobOutcome.ERROR]

    def summary(self, duration: float) -> ScheduleRunSummary:
        """Log the poll, then sum it up for its schedule."""
        targets = self.counts.targets
        added, updated = targets[JobOutcome.ADDED], targets[JobOutcome.UPDATED]
        errors = self.errors() + self.unreachable
        # A poll that found nothing new is routine; one that changed the
        # library, queued downloads or hit errors is worth reading.
        logger.log(
            logging.INFO
            if added or updated or self.queued or errors
            else logging.DEBUG,
            "Incremental sync finished in %s - added %d, updated %d, unchanged %d, "
            "errors %d; queued %d downloads (%d titles failed to queue)",
            format_duration(duration),
            added,
            updated,
            targets[JobOutcome.UNCHANGED],
            targets[JobOutcome.ERROR],
            self.queued[JobOutcome.QUEUED],
            self.queued[JobOutcome.ERROR],
        )
        counts = {
            "added": len(self.created),
            "queued": self.queued[JobOutcome.QUEUED],
            "failed": errors,
        }
        return ScheduleRunSummary(
            duration_seconds=round(duration, 2),
            counts={name: count for name, count in counts.items() if count},
            failed=bool(errors),
        )


class SyncEngine:
    """Runs syncs by hand or as a schedule says: full ones and polls for new media."""

    def __init__(
        self,
        *,
        downloads: DownloadQueue,
        asset_locks: KeyedLock[int | str],
        provider_registry: ProviderRegistry,
        publisher: EventPublisher,
        jobs: Jobs,
        local_assets: LocalAssets,
        app_config: Settings,
        database: Database,
        config_dir: Path,
        tmdb_client: TMDBClient,
        groups: CollectionGroupRunner,
        server_copies: ServerCopies,
    ) -> None:
        self._database = database
        self._publisher = publisher
        self.jobs = jobs
        self.downloads = downloads
        self._asset_locks = asset_locks
        self.provider_registry = provider_registry
        self._enrichment = TmdbEnrichment(
            app_config=app_config, database=database, tmdb_client=tmdb_client
        )
        self.reconciler = LibraryReconciler(
            publisher=publisher,
            local_assets=local_assets,
            downloads=downloads,
            asset_locks=asset_locks,
            app_config=app_config,
            database=database,
        )
        self._full = FullSync(
            provider_registry=provider_registry,
            reconciler=self.reconciler,
            enrichment=self._enrichment,
            collections=CollectionSync(
                publisher=publisher,
                database=database,
                downloads=downloads,
                asset_locks=asset_locks,
                provider_registry=provider_registry,
                checks=server_copies,
            ),
            groups=groups,
            config_dir=config_dir,
        )
        #: Held by whichever reconciles the library: a full sync or a poll.
        self._turn = asyncio.Lock()

    async def run_schedule(
        self, saved: SavedSchedule, report: WaitReporter, name: str | None
    ) -> ScheduleRunResult:
        """Run one saved schedule once nothing it conflicts with is running.

        A full sync waits for Assets, Renamer and Audit to finish; polling only
        adds items, so it shares the library with them.
        """
        config = SyncScheduleConfig.model_validate(saved.payload)
        if config.mode == "full":
            ended = await self.jobs.run(
                JobKind.SYNC, self._full_sync(config), schedule=name, report=report
            )
            return ScheduleRunResult(job_run_summary([ended], _FULL_SYNC_COUNTERS))

        # A poll is no run of its own: its schedule reports what it did.
        if self._turn.locked():
            report(JobKind.SYNC.label)
        async with self._turn:
            report(None)
            advanced, summary = await self._poll_new_media(
                config, IncrementalSyncState.model_validate(saved.state)
            )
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
            if await self._poll_server(
                provider,
                since - POLL_OVERLAP,
                frozenset(server_order[:position]),
                config,
                tally,
            ):
                checkpoints[provider.server_id] = now
        # New titles get their TMDB facts immediately, so criteria match them before
        # the next full sync.
        if await self._enrichment.read_new(tally.created):
            await emit_library_items_upserted(
                tally.created, self._publisher, database=self._database
            )
        summary = tally.summary(max(0.0, time.monotonic() - start_time))
        advanced = IncrementalSyncState(checkpoints=checkpoints)
        return (None if advanced == state else advanced), summary

    async def _poll_server(
        self,
        provider: Provider,
        since: datetime,
        earlier: frozenset[int],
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
                run = ServerRun(provider.server_id, tally.counts.report, earlier)
                await self.reconciler.reconcile(recent_items, run)
                await emit_library_items_upserted(
                    run.claimed, self._publisher, database=self._database
                )
                tally.created.extend(run.created)
                tally.queued += await queue_overturedb_downloads_for_items(
                    run.created,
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

    def run_sync(self, body: SyncRunRequest) -> StatusResponse:
        """Start the full sync *body* asks for, unless one is running.

        Raises:
            ConflictError: While Assets, Renamer or Audit is running.
        """
        return StatusResponse.start(
            started=self.jobs.start(JobKind.SYNC, self._full_sync(body))
        )

    def _full_sync(self, body: SyncRunRequest) -> JobBody:
        """Return the job body for the full sync *body* asks for."""

        async def full_sync(job: ManagedJob) -> None:
            async with self._turn:
                await self._full.run(job, body)

        return full_sync
