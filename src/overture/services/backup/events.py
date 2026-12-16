"""Backup WebSocket lifecycle publishing."""

lazy from datetime import datetime

lazy from overture.db.session import Database
lazy from overture.domain import JobKind
lazy from overture.jobs.lifecycle import ManagedJobLifecycle
lazy from overture.jobs.runner import JobContext, JobPersistence
lazy from overture.jobs.slot import ManagedBackgroundJob
lazy from overture.ws.events import EventPublisher


class BackupEvents:
    """Own backup lifecycle publishing and snapshot state."""

    def __init__(self, publisher: EventPublisher) -> None:
        self.job = ManagedBackgroundJob(ManagedJobLifecycle(JobKind.BACKUP), publisher)
        self._publisher = publisher

    def context(
        self,
        *,
        scheduled: bool,
        started_at: datetime,
        database: Database,
    ) -> JobContext:
        """Give each backup the same durable lifecycle as background operations."""
        lifecycle = ManagedJobLifecycle(
            JobKind.BACKUP,
            event_job_id="backup:scheduled" if scheduled else "backup:manual",
            target={"scheduled": scheduled},
        )
        return JobContext(
            lifecycle=lifecycle,
            started_at=started_at,
            save_snapshot=self.job.save_snapshot,
            save_resume_snapshot=self.job.save_resume_snapshot,
            publisher=self._publisher,
            persistence=JobPersistence(database, lifecycle, started_at),
        )
