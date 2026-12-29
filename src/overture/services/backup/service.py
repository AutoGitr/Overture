"""Manual and scheduled backups with shared storage and lifecycle events."""

lazy import logging

lazy from overture.config import Settings
lazy from overture.db.session import Database
lazy from overture.domain import JobKind
lazy from overture.jobs.registry import Jobs
lazy from overture.jobs.runner import ManagedJob
lazy from overture.schemas.backup import (
    BackupCreatedResponse,
    BackupListResponse,
    BackupScheduleResponse,
    BackupScheduleUpdate,
)
lazy from overture.services.backup.files import BackupStore
lazy from overture.services.retention import run_retention_pass
lazy from overture.services.schedules.scheduler import (
    SchedulerService,
)
lazy from overture.services.schedules.store import (
    BACKUP_SCHEDULE,
    BackupPayload,
    Schedule,
    load_schedule,
    save_schedule,
)
lazy from overture.services.storage.image_cache import ImageCache
lazy from overture.utils.errors import ConflictError, OvertureError

logger = logging.getLogger(__name__)

#: The scheduler job that takes the automatic backups.
_SCHEDULED_BACKUP_JOB = "auto_backup"
#: Clears out expired rows and cached images, after the default time of a backup.
_RETENTION_CRON = "30 4 * * *"


class BackupService:
    """Own manual backups, scheduled backups, and their saved schedule."""

    def __init__(
        self,
        *,
        scheduler: SchedulerService,
        jobs: Jobs,
        store: BackupStore,
        image_cache: ImageCache,
        app_config: Settings,
        database: Database,
    ) -> None:
        self._app_config = app_config
        self._database = database
        self._image_cache = image_cache
        self.scheduler = scheduler
        self.jobs = jobs
        self.store = store

    async def _back_up(self, _job: ManagedJob) -> BackupCreatedResponse:
        """Write one backup, keeping as many as the schedule says."""
        async with self._database.read_session() as session:
            schedule = await load_schedule(session, BACKUP_SCHEDULE)
        return await self.store.create(retention=schedule.payload.retention)

    async def backup_now(self) -> BackupCreatedResponse:
        """Back the database up now.

        Raises:
            ConflictError: When a backup is already running.
            OvertureError: When the backup could not be written.
        """
        created: list[BackupCreatedResponse] = []

        async def back_up(job: ManagedJob) -> None:
            created.append(await self._back_up(job))

        if (task := self.jobs[JobKind.BACKUP].start(back_up)) is None:
            raise ConflictError("A backup is already in progress")
        ended = await task
        if not created:
            error = None if ended is None else ended.error
            raise OvertureError(error or "The backup was stopped")
        return created[0]

    async def backup_before_upgrade(self, revision: str) -> None:
        """Keep the schema at *revision* restorable; the next scheduled backup prunes.

        An upgrade that failed changed nothing, so trying it again replaces the
        backup taken before it rather than keeping another copy of the same data.
        """
        created = await self.store.create(retention=None, revision=revision)
        logger.info("Backed up the database before upgrading it: %s", created.filename)

    async def list_backups(self) -> BackupListResponse:
        """Return all existing backups, newest first."""
        return BackupListResponse(
            directory=str(self.store.directory),
            backups=await self.store.list_backups(),
        )

    async def get_schedule(self) -> BackupScheduleResponse:
        """Return the current backup schedule configuration."""
        async with self._database.read_session() as session:
            schedule = await load_schedule(session, BACKUP_SCHEDULE)
        return self._schedule_response(schedule)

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
            )
        self._schedule_job(
            enabled=updated.enabled, cron_expression=updated.cron_expression
        )
        if body.retention is not None:
            await self.store.prune(updated.payload.retention)
        return self._schedule_response(updated)

    def _schedule_response(
        self, schedule: Schedule[BackupPayload]
    ) -> BackupScheduleResponse:
        return BackupScheduleResponse(
            enabled=schedule.enabled,
            cron_expression=schedule.cron_expression,
            retention=schedule.payload.retention,
            next_run=self.scheduler.next_run(_SCHEDULED_BACKUP_JOB),
        )

    async def start(self) -> None:
        """Start the backup scheduler."""
        await self.store.clean_abandoned()
        async with self._database.read_session() as session:
            schedule = await load_schedule(session, BACKUP_SCHEDULE)

        self._schedule_job(
            enabled=schedule.enabled,
            cron_expression=schedule.cron_expression,
        )
        self.scheduler.set_cron_job(
            "retention",
            "Storage clean-up",
            enabled=True,
            func=self._run_retention,
            cron_expression=_RETENTION_CRON,
        )
        logger.debug("Backup scheduler started")

    async def _run_retention(self) -> None:
        await run_retention_pass(database=self._database, image_cache=self._image_cache)

    async def stop(self) -> None:
        """Let a backup being written finish, and take no more."""
        await self.store.close()
        await self.jobs[JobKind.BACKUP].wait_idle()
        logger.debug("Backup scheduler stopped")

    def _schedule_job(self, *, enabled: bool, cron_expression: str) -> None:
        """Schedule or remove the background job."""
        self.scheduler.set_cron_job(
            _SCHEDULED_BACKUP_JOB,
            "Automatic backups",
            enabled=enabled,
            func=self._run_scheduled_backup,
            cron_expression=cron_expression,
        )

    async def _run_scheduled_backup(self) -> None:
        if (
            self.jobs[JobKind.BACKUP].start(self._back_up, schedule="Automatic backups")
            is None
        ):
            logger.info("Skipped a scheduled backup: one is already running")
