"""Catalog service: scheduling, sync lifecycle, and status.

Catalog I/O lives in ``remote``.
"""

lazy import logging
lazy from pathlib import Path

lazy from overture.config import Settings
lazy from overture.db.session import Database
lazy from overture.domain import JobKind, JobOutcome
lazy from overture.jobs.registry import Jobs
lazy from overture.jobs.runner import ManagedJob
lazy from overture.schemas.catalog import (
    CatalogStatus,
    CatalogSyncStats,
)
lazy from overture.schemas.common import Status, StatusResponse
lazy from overture.services.catalog import importer, remote
lazy from overture.services.catalog.browse import CatalogBrowser
lazy from overture.services.catalog.export import export_archive
lazy from overture.services.catalog.issue import CatalogIssues
lazy from overture.services.needs import AssetNeeds
lazy from overture.services.schedules.scheduler import SchedulerService
lazy from overture.services.schedules.store import (
    CATALOG_SCHEDULE,
    CatalogImport,
    CatalogPayload,
    Schedule,
    load_schedule,
    patch_payload,
    save_schedule,
)
lazy from overture.services.served import ServedFile
lazy from overture.utils.time import utc_now
lazy from overture.ws.events import EventPublisher

logger = logging.getLogger(__name__)

#: The scheduler job that syncs the catalog.
_SCHEDULED_SYNC_JOB = "catalog_sync"


class CatalogService:
    """Scheduling, sync lifecycle, and status for the catalog.

    Reading the catalog is left to its ``browser`` and ``issues``.
    """

    def __init__(
        self,
        *,
        scheduler: SchedulerService,
        publisher: EventPublisher,
        jobs: Jobs,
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
        self.jobs = jobs
        self.scheduler = scheduler
        self.browser = CatalogBrowser(database=database)
        self.issues = CatalogIssues(database=database)

    async def start(self) -> None:
        """Start the catalog scheduler, and a first sync when none has run.

        OvertureDB starts enabled, so a new install has the catalog without
        waiting for the schedule.
        """
        async with self._database.read_session() as session:
            schedule = await load_schedule(session, CATALOG_SCHEDULE)
        self._schedule_job(schedule)
        if schedule.enabled and schedule.payload.last_synced_at is None:
            self.start_background_sync()
        logger.debug("OvertureDB scheduler started")

    async def set_enabled(self, *, enabled: bool) -> CatalogStatus:
        """Persist enabled state, recompute asset needs, and reschedule."""
        async with self._database.write_session() as session:
            schedule = await save_schedule(
                session,
                CATALOG_SCHEDULE,
                enabled=enabled,
            )
        self._schedule_job(schedule)
        await self._needs.apply_all()
        status = self.status_from_schedule(schedule)
        self._publisher.publish("catalog.updated", status)
        return status

    async def get_status(self) -> CatalogStatus:
        """Return the catalog's state and its last sync."""
        async with self._database.read_session() as session:
            schedule = await load_schedule(session, CATALOG_SCHEDULE)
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
            next_run=self.scheduler.next_run(_SCHEDULED_SYNC_JOB),
        )

    def _schedule_job(self, schedule: Schedule[CatalogPayload]) -> None:
        self.scheduler.set_cron_job(
            _SCHEDULED_SYNC_JOB,
            "Automatic OvertureDB sync",
            enabled=schedule.enabled,
            func=self._run_scheduled_sync,
            cron_expression=schedule.cron_expression,
        )

    async def _run_scheduled_sync(self) -> None:
        if (
            self.jobs[JobKind.CATALOG_SYNC].start(
                self.run_sync, schedule="Automatic sync"
            )
            is None
        ):
            logger.info("Skipped a scheduled OvertureDB sync: one is already running")

    async def sync_now(self) -> StatusResponse:
        """Start a catalog sync, unless the catalog is off or one is running."""
        if not (await self.get_status()).enabled:
            return StatusResponse(status=Status.DISABLED)
        return StatusResponse.start(started=self.start_background_sync())

    async def _imported_sha256(self) -> str | None:
        """Return the SHA-256 of the catalog this release last imported whole."""
        async with self._database.read_session() as session:
            schedule = await load_schedule(session, CATALOG_SCHEDULE)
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

    async def run_sync(self, job: ManagedJob) -> None:
        """Download, validate, and persist the catalog, and tell the clients."""
        stats = CatalogSyncStats()
        try:
            changed = await self._import(job, stats)
        except Exception:
            # The replacement transaction rolled back; no imported rows survived.
            await self._record(
                last_status="failed",
                last_stats=stats.model_copy(
                    update={
                        "errors": stats.errors + 1,
                        "items": 0,
                        "movies": 0,
                        "shows": 0,
                        "collections": 0,
                        "seasons": 0,
                    }
                ),
            )
            raise
        finally:
            self._publisher.publish("catalog.updated", await self.get_status())
        if changed:
            # OvertureDB's No theme flags decide which themes are wanted.
            await self._needs.apply_all()

    async def _import(self, job: ManagedJob, stats: CatalogSyncStats) -> bool:
        """Import the published catalog; ``False`` when it is the one in use."""
        synced_at = utc_now()
        # A sync started by hand reads the catalog again, whatever is in use.
        previous_sha256 = (
            None if job.schedule is None else await self._imported_sha256()
        )
        await job.report(
            JobOutcome.STARTED,
            "OvertureDB sync",
            "downloading the catalog",
            finished=False,
        )
        published = await importer.download(stats, previous_sha256=previous_sha256)
        if published is None:
            await self._record(last_status="success", last_synced_at=synced_at)
            await job.report(
                JobOutcome.UNCHANGED,
                "OvertureDB catalog",
                "already up to date",
                finished=False,
            )
            return False
        digest, data = published
        entries = await importer.read(data)
        await job.report(
            JobOutcome.CHECKED,
            "OvertureDB catalog",
            f"validated {len(entries)} entries; importing",
            finished=False,
        )
        async with self._database.write_session() as session:
            await importer.replace(session, entries, stats)
            await patch_payload(
                session,
                CATALOG_SCHEDULE,
                last_status="success",
                last_synced_at=synced_at,
                last_stats=stats,
                last_import=CatalogImport(sha256=digest, version=self._app_version),
            )
        await job.report(
            JobOutcome.UPDATED,
            "OvertureDB catalog",
            f"imported {stats.items} items "
            f"({stats.movies} movies, {stats.shows} shows, "
            f"{stats.seasons} seasons) and {stats.collections} collections",
            finished=False,
        )
        return True

    async def _record(self, **changes: object) -> None:
        """Record how the latest sync went."""
        async with self._database.write_session() as session:
            await patch_payload(session, CATALOG_SCHEDULE, **changes)

    def start_background_sync(self) -> bool:
        """Kick off a background sync task; returns False if already running."""
        return self.jobs[JobKind.CATALOG_SYNC].start(self.run_sync) is not None

    async def export_selections(self) -> ServedFile:
        """Export saved selections as an archive for an OvertureDB contribution."""
        return await export_archive(self._database, self._config_dir)
