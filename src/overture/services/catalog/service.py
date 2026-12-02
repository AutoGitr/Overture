"""Catalog service: scheduling, sync lifecycle, and status.

Catalog I/O lives in ``remote``. Candidate and record lookup lives in ``lookup``.
"""

lazy import logging
lazy from datetime import datetime
lazy from functools import partial
lazy from pathlib import Path

lazy import httpx2
lazy from fastapi.responses import FileResponse
lazy from sqlalchemy.exc import SQLAlchemyError

lazy from ... import protocols
lazy from ...config import Settings
lazy from ...db.session import Database
lazy from ...domain import CatalogMediaType
lazy from ...jobs.kinds import JobKind, LifecycleStatus
lazy from ...jobs.lifecycle import ManagedJobLifecycle
lazy from ...jobs.progress_log import JobLogEntry, JobOutcome, log_entry
lazy from ...jobs.runner import JobContext
lazy from ...jobs.slot import ManagedBackgroundJob
lazy from ...schemas.catalog import (
    CatalogRecord,
    CatalogSources,
    CatalogStatus,
    CatalogSyncStats,
    ContributionIssue,
)
lazy from ...schemas.common import Status, StatusResponse
lazy from ...utils.temporary import operation_directory
lazy from ...utils.time import utc_now, utc_now_iso
lazy from ..needs import AssetNeeds
lazy from ..schedule_store import (
    CATALOG_SCHEDULE,
    CatalogImport,
    CatalogPayload,
    Schedule,
    load_schedule,
    patch_payload,
    save_schedule,
)
lazy from ..scheduler import SchedulerService
lazy from . import remote, staging
lazy from .browse import CatalogBrowser
lazy from .export import export_archive
lazy from .issue import collection_issue, item_issue
lazy from .lookup import (
    get_record_for_collection,
    get_record_for_entry,
    get_record_for_item,
    get_sources_for_item,
)

logger = logging.getLogger(__name__)

#: The scheduler job that syncs the catalog.
_SCHEDULED_SYNC_JOB = "catalog_sync"


class CatalogService:
    """Scheduling, sync lifecycle, and status for the catalog.

    Heavy lifting is split across ``remote``, ``lookup`` and ``browse``.
    """

    def __init__(
        self,
        *,
        scheduler: SchedulerService,
        publisher: protocols.EventPublisher,
        app_config: Settings,
        database: Database,
        config_dir: Path,
        needs: AssetNeeds,
        app_version: str,
    ) -> None:
        """Sync the catalog as release *app_version* reads it."""
        self._app_config = app_config
        self._app_version = app_version
        self._needs = needs
        self._database = database
        self._config_dir = config_dir
        self._publisher = publisher
        self.scheduler = scheduler
        self.browser = CatalogBrowser(database=database)
        self.job = ManagedBackgroundJob(
            ManagedJobLifecycle(
                JobKind.CATALOG_SYNC,
                event_job_id="catalog:sync",
                target={"catalog_url": remote.CATALOG_URL},
            ),
            publisher,
            database=database,
        )

    async def start(self) -> None:
        """Start the catalog scheduler, and a first sync when none has run.

        OvertureDB starts enabled, so a new install has the catalog without
        waiting for the schedule.
        """
        async with self._database.read_session() as session:
            schedule = await load_schedule(
                session, CATALOG_SCHEDULE, timezone=self._app_config.TZ
            )
        self._schedule_job(schedule)
        if schedule.enabled and schedule.payload.last_synced_at is None:
            self.start_background_sync()
        logger.debug("OvertureDB scheduler started")

    async def stop(self) -> None:
        """Stop the catalog scheduler."""
        await self.job.shutdown()
        logger.debug("OvertureDB scheduler stopped")

    async def set_enabled(self, *, enabled: bool) -> CatalogStatus:
        """Persist enabled state, recompute asset needs, and reschedule."""
        async with self._database.write_session() as session:
            schedule = await save_schedule(
                session,
                CATALOG_SCHEDULE,
                enabled=enabled,
                timezone=self._app_config.TZ,
            )
        self._schedule_job(schedule)
        await self._needs.apply_all()
        status = self.status_from_schedule(schedule)
        await self._publisher.broadcast("catalog.updated", status)
        return status

    async def get_status(self) -> CatalogStatus:
        """Return the catalog's state and its last sync."""
        async with self._database.read_session() as session:
            schedule = await load_schedule(
                session, CATALOG_SCHEDULE, timezone=self._app_config.TZ
            )
        return self.status_from_schedule(schedule)

    def status_from_schedule(self, schedule: Schedule[CatalogPayload]) -> CatalogStatus:
        """Return the public status a saved schedule describes."""
        return CatalogStatus(
            enabled=schedule.enabled,
            repo_url=remote.OVERTUREDB_REPO_URL,
            catalog_url=remote.CATALOG_URL,
            last_synced_at=schedule.payload.last_synced_at,
            last_status=schedule.payload.last_status,
            last_stats=schedule.payload.last_stats,
            timezone=schedule.timezone,
            next_run=self.scheduler.job_info(_SCHEDULED_SYNC_JOB).next_run,
        )

    def _schedule_job(self, schedule: Schedule[CatalogPayload]) -> None:
        if self.scheduler.set_cron_job(
            _SCHEDULED_SYNC_JOB,
            enabled=schedule.enabled,
            func=self._run_scheduled_sync,
            cron_expression=schedule.cron_expression,
        ):
            logger.info("OvertureDB sync scheduled (%s)", schedule.cron_expression)
        else:
            logger.info("Scheduled OvertureDB sync disabled")

    async def _run_scheduled_sync(self) -> None:
        if not self.start_background_sync(scheduled=True):
            logger.info("Skipped a scheduled OvertureDB sync: one is already running")

    async def sync_now(self) -> StatusResponse:
        """Start a catalog sync, unless the catalog is off or one is running."""
        if not (await self.get_status()).enabled:
            return StatusResponse(status=Status.DISABLED)
        return StatusResponse.start(started=self.start_background_sync())

    @staticmethod
    async def _publish_sync_event(
        status: LifecycleStatus,
        *,
        context: JobContext,
        stats: CatalogSyncStats,
        log: JobLogEntry | None = None,
        error: str | None = None,
        snapshot: bool = False,
    ) -> None:
        await context.publish_lifecycle(
            status,
            finished_at=utc_now_iso()
            if status in {LifecycleStatus.COMPLETED, LifecycleStatus.FAILED}
            else None,
            stats=stats.model_dump(),
            log=log,
            error=error,
            snapshot=snapshot,
        )

    async def _imported_sha256(self) -> str | None:
        """Return the SHA-256 of the catalog this release last imported whole."""
        async with self._database.read_session() as session:
            schedule = await load_schedule(
                session, CATALOG_SCHEDULE, timezone=self._app_config.TZ
            )
        payload = schedule.payload
        imported = payload.last_import
        if (
            payload.last_status == "success"
            and payload.last_stats is not None
            and payload.last_stats.entries > 0
            and imported is not None
            and imported.version == self._app_version
        ):
            return imported.sha256
        return None

    async def _record_unchanged(self, context: JobContext, synced_at: datetime) -> None:
        """Record a scheduled check that found the published catalog unchanged."""
        async with self._database.write_session() as session:
            schedule = await load_schedule(
                session, CATALOG_SCHEDULE, timezone=self._app_config.TZ
            )
            stats = schedule.payload.last_stats or CatalogSyncStats()
            await patch_payload(
                session,
                CATALOG_SCHEDULE,
                last_status="success",
                last_synced_at=synced_at,
            )
        await self._publish_sync_event(
            LifecycleStatus.COMPLETED,
            context=context,
            stats=stats,
            log=log_entry(
                JobOutcome.UNCHANGED, "OvertureDB catalog", "already up to date"
            ),
            snapshot=True,
        )

    async def run_sync(self, context: JobContext, *, scheduled: bool = False) -> None:
        """Download, validate, and persist the catalog."""
        synced_at = utc_now()
        stats = CatalogSyncStats()
        previous_sha256 = await self._imported_sha256() if scheduled else None
        unchanged = False

        try:
            await self._publish_sync_event(
                LifecycleStatus.STARTED,
                context=context,
                stats=stats,
                log=log_entry(
                    JobOutcome.STARTED, "OvertureDB sync", "downloading the catalog"
                ),
            )
            with operation_directory(self._config_dir) as directory:
                source = directory / "catalog.jsonl"
                snapshot = directory / "catalog.sqlite"
                digest = await staging.download(
                    source, stats, previous_sha256=previous_sha256
                )
                if digest is None:
                    unchanged = True
                else:
                    stats.entries = await staging.prepare(
                        source, snapshot, app_config=self._app_config
                    )
                    await self._publish_sync_event(
                        LifecycleStatus.PROGRESS,
                        context=context,
                        stats=stats,
                        log=log_entry(
                            JobOutcome.CHECKED,
                            "OvertureDB catalog",
                            f"validated {stats.entries} entries; importing",
                        ),
                    )
                    async with self._database.write_session() as session:
                        await staging.replace(session, snapshot, synced_at, stats)
                        await patch_payload(
                            session,
                            CATALOG_SCHEDULE,
                            last_status="success",
                            last_synced_at=synced_at,
                            last_stats=stats,
                            last_import=CatalogImport(
                                sha256=digest, version=self._app_version
                            ),
                        )
        except (
            httpx2.HTTPError,
            ValueError,
            TypeError,
            OSError,
            SQLAlchemyError,
        ) as exc:
            # The replacement transaction rolled back; no imported rows survived.
            stats = stats.model_copy(
                update={
                    "errors": stats.errors + 1,
                    "items": 0,
                    "movies": 0,
                    "shows": 0,
                    "seasons": 0,
                }
            )
            async with self._database.write_session() as session:
                await patch_payload(
                    session,
                    CATALOG_SCHEDULE,
                    last_status="failed",
                    last_stats=stats,
                )
            await self._publish_sync_event(
                LifecycleStatus.FAILED,
                context=context,
                stats=stats,
                error=str(exc),
                snapshot=True,
            )
        else:
            if unchanged:
                await self._record_unchanged(context, synced_at)
            else:
                # OvertureDB's No theme flags decide which themes are wanted.
                await self._needs.apply_all()
                await self._publish_sync_event(
                    LifecycleStatus.COMPLETED,
                    context=context,
                    stats=stats,
                    log=log_entry(
                        JobOutcome.UPDATED,
                        "OvertureDB catalog",
                        f"imported {stats.items} items "
                        f"({stats.movies} movies, {stats.shows} shows, "
                        f"{stats.seasons} seasons) and {stats.collections} collections",
                    ),
                    snapshot=True,
                )
        await self._publisher.broadcast("catalog.updated", await self.get_status())

    def start_background_sync(self, *, scheduled: bool = False) -> bool:
        """Kick off a background sync task; returns False if already running."""
        return self.job.start_with_context(partial(self.run_sync, scheduled=scheduled))

    async def export_selections(self) -> FileResponse:
        """Export saved selections as an archive for an OvertureDB contribution."""
        return await export_archive(self._database, self._config_dir)

    async def get_sources_for_item(self, item_id: int) -> CatalogSources:
        """Look up catalog candidates for an item."""
        return await get_sources_for_item(item_id, database=self._database)

    async def get_issue_for_item(self, item_id: int) -> ContributionIssue:
        """Return the issue contributing one item's saved selections."""
        return await item_issue(item_id, database=self._database)

    async def get_issue_for_collection(self, collection_id: int) -> ContributionIssue:
        """Return the issue contributing one collection's art and theme."""
        return await collection_issue(collection_id, database=self._database)

    async def get_record_for_item(self, item_id: int) -> CatalogRecord:
        """Look up catalog record for an item."""
        return await get_record_for_item(item_id, database=self._database)

    async def get_record_for_collection(self, collection_id: int) -> CatalogRecord:
        """Look up the catalog record of a library collection."""
        return await get_record_for_collection(collection_id, database=self._database)

    async def get_record_for_entry(
        self, media_type: CatalogMediaType, entry_key: str
    ) -> CatalogRecord:
        """Look up the catalog record an entry name identifies."""
        return await get_record_for_entry(
            media_type, entry_key, database=self._database
        )
