"""Manual and scheduled backups with shared storage and lifecycle events."""

lazy import asyncio
lazy import logging
lazy import sqlite3

lazy from sqlalchemy.exc import SQLAlchemyError

lazy from ...config import Settings
lazy from ...db.session import Database
lazy from ...jobs.kinds import LifecycleStatus
lazy from ...schemas.backup import (
    BackupCreatedResponse,
    BackupListResponse,
    BackupScheduleResponse,
    BackupScheduleUpdate,
)
lazy from ...utils.errors import PublicServiceError
lazy from ...utils.time import utc_now_iso
lazy from ..retention import run_retention_pass
lazy from ..schedule_store import (
    BACKUP_SCHEDULE,
    BackupPayload,
    Schedule,
    load_schedule,
    save_schedule,
)
lazy from ..scheduler import ScheduledJobInfo, SchedulerService
lazy from ..storage.image_cache import ImageCache
lazy from .events import BackupEvents
lazy from .files import BackupInProgressError, BackupStore

logger = logging.getLogger(__name__)

#: The scheduler job that takes the automatic backups.
_SCHEDULED_BACKUP_JOB = "auto_backup"
#: Errors a backup reports instead of crashing its caller.
_BACKUP_ERRORS = (SQLAlchemyError, OSError, RuntimeError, sqlite3.Error, ValueError)


def backup_schedule_response(
    schedule: Schedule[BackupPayload],
    *,
    next_run: str | None,
) -> BackupScheduleResponse:
    """Map stored schedule data plus runtime state to the public response."""
    return BackupScheduleResponse.model_validate(
        {
            "enabled": schedule.enabled,
            "cron_expression": schedule.cron_expression,
            "retention": schedule.payload.retention,
            "timezone": schedule.timezone,
            "next_run": next_run,
        }
    )


class BackupService:
    """Own manual backups, scheduled backups, and their saved schedule."""

    def __init__(
        self,
        *,
        scheduler: SchedulerService,
        events: BackupEvents,
        store: BackupStore,
        image_cache: ImageCache,
        app_config: Settings,
        database: Database,
    ) -> None:
        self._app_config = app_config
        self._database = database
        self._image_cache = image_cache
        self.scheduler = scheduler
        self.events = events
        self.store = store
        self._lock = asyncio.Lock()

    async def _backup(self, *, scheduled: bool) -> BackupCreatedResponse:
        """Write one backup, announcing it as it goes.

        Raises:
            BackupInProgressError: When a manual backup finds one running.
        """
        if not scheduled and self._lock.locked():
            raise BackupInProgressError("A backup is already in progress")
        async with self._lock:
            return await self._create_backup(scheduled=scheduled)

    async def _create_backup(self, *, scheduled: bool) -> BackupCreatedResponse:
        context = self.events.context(
            scheduled=scheduled, started_at=utc_now_iso(), database=self._database
        )
        try:
            async with self._database.read_session() as session:
                schedule = await load_schedule(
                    session, BACKUP_SCHEDULE, timezone=self._app_config.TZ
                )
            await context.publish_lifecycle(
                LifecycleStatus.STARTED, scheduled=scheduled
            )
            created = await self.store.create(
                retention=schedule.payload.retention, reject_if_busy=not scheduled
            )
        except asyncio.CancelledError:
            context.shutdown_event.set()
            await context.publish_lifecycle(
                LifecycleStatus.STOPPED,
                scheduled=scheduled,
                finished_at=utc_now_iso(),
                snapshot=True,
            )
            raise
        except _BACKUP_ERRORS as exc:
            await context.publish_lifecycle(
                LifecycleStatus.FAILED,
                scheduled=scheduled,
                finished_at=utc_now_iso(),
                error=str(exc),
                snapshot=True,
            )
            raise
        await context.publish_lifecycle(
            LifecycleStatus.COMPLETED,
            scheduled=scheduled,
            finished_at=utc_now_iso(),
            filename=created.filename,
            snapshot=True,
        )
        return created

    async def backup_now(self) -> BackupCreatedResponse:
        """Back the database up now, refusing to queue behind a running backup."""
        try:
            return await self._backup(scheduled=False)
        except _BACKUP_ERRORS as exc:
            status_code = 409 if isinstance(exc, BackupInProgressError) else 500
            raise PublicServiceError(status_code, str(exc)) from exc

    async def backup_before_upgrade(self, revision: str) -> None:
        """Keep the schema at *revision* restorable; the next scheduled backup prunes.

        An upgrade that failed changed nothing, so trying it again replaces the
        backup taken before it rather than keeping another copy of the same data.
        """
        created = await self.store.create(retention=None, revision=revision)
        logger.info("Backed up the database before upgrading it: %s", created.filename)

    def list_backups(self) -> BackupListResponse:
        """Return all existing backups, newest first."""
        return BackupListResponse(
            directory=str(self.store.directory), backups=self.store.list_backups()
        )

    async def get_schedule(self) -> BackupScheduleResponse:
        """Return the current backup schedule configuration."""
        async with self._database.read_session() as session:
            schedule = await load_schedule(
                session, BACKUP_SCHEDULE, timezone=self._app_config.TZ
            )
        runtime = self.get_schedule_info()
        return backup_schedule_response(schedule, next_run=runtime.next_run)

    async def update_schedule(
        self,
        body: BackupScheduleUpdate,
    ) -> BackupScheduleResponse:
        """Update the backup schedule; a new retention applies at once."""
        async with self._database.write_session() as session:
            updated = await save_schedule(
                session,
                BACKUP_SCHEDULE,
                enabled=body.enabled,
                cron_expression=body.cron_expression,
                payload=(
                    BackupPayload(retention=body.retention)
                    if body.retention is not None
                    else None
                ),
                timezone=self._app_config.TZ,
            )
        self._schedule_job(
            enabled=updated.enabled, cron_expression=updated.cron_expression
        )
        if body.retention is not None:
            await self.store.prune(updated.payload.retention)
        runtime = self.get_schedule_info()
        return backup_schedule_response(updated, next_run=runtime.next_run)

    async def start(self) -> None:
        """Start the backup scheduler."""
        await self.store.clean_abandoned()
        async with self._database.read_session() as session:
            schedule = await load_schedule(
                session, BACKUP_SCHEDULE, timezone=self._app_config.TZ
            )

        self._schedule_job(
            enabled=schedule.enabled,
            cron_expression=schedule.cron_expression,
        )
        self.scheduler.set_interval_job(
            "retention",
            enabled=True,
            func=self._run_retention,
            minutes=24 * 60,
        )
        logger.debug("Backup scheduler started")

    async def _run_retention(self) -> None:
        await run_retention_pass(database=self._database, image_cache=self._image_cache)

    async def stop(self) -> None:
        """Drain the current backup and its journal before storage closes."""
        await self.store.close()
        async with self._lock:
            pass
        logger.debug("Backup scheduler stopped")

    def _schedule_job(self, *, enabled: bool, cron_expression: str) -> None:
        """Schedule or remove the background job."""
        if self.scheduler.set_cron_job(
            _SCHEDULED_BACKUP_JOB,
            enabled=enabled,
            func=self._run_scheduled_backup,
            cron_expression=cron_expression,
        ):
            logger.info("Automatic backups scheduled (%s)", cron_expression)
        else:
            logger.info("Automatic backups disabled")

    async def _run_scheduled_backup(self) -> None:
        """Take a scheduled backup; its failure is announced, not raised."""
        try:
            await self._backup(scheduled=True)
        except _BACKUP_ERRORS:
            logger.debug("The scheduled backup failed", exc_info=True)

    def get_schedule_info(self) -> ScheduledJobInfo:
        """Return schedule info."""
        return self.scheduler.job_info(_SCHEDULED_BACKUP_JOB, include_trigger=True)
