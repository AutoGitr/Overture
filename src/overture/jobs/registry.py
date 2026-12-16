"""Runtime-owned background jobs shared by services and realtime snapshots."""

lazy import asyncio

lazy from overture.db.session import Database
lazy from overture.domain import JobKind
lazy from overture.jobs.gate import LibraryGate
lazy from overture.jobs.lifecycle import ManagedJobLifecycle
lazy from overture.jobs.slot import ManagedBackgroundJob
lazy from overture.ws.events import EventPublisher


class BackgroundJobRegistry:
    """Named slots for long-running router-owned jobs."""

    def __init__(
        self, publisher: EventPublisher, *, database: Database | None = None
    ) -> None:
        def slot(kind: JobKind) -> ManagedBackgroundJob:
            return ManagedBackgroundJob(
                ManagedJobLifecycle(kind), publisher, database=database
            )

        self.art_match = slot(JobKind.ASSETS_ART)
        self.theme_match = slot(JobKind.ASSETS_THEMES)
        self.renamer = slot(JobKind.RENAMER)
        self.audit = slot(JobKind.AUDIT)
        #: Fixes audit findings apart from the audit, whose results it marks.
        self.audit_fix = slot(JobKind.AUDIT_FIX)
        #: Shared with the sync engine, whose full syncs these jobs exclude.
        self.library_gate = LibraryGate()

    def values(self) -> tuple[ManagedBackgroundJob, ...]:
        """Return every managed job."""
        return (
            self.art_match,
            self.theme_match,
            self.renamer,
            self.audit,
            self.audit_fix,
        )

    async def stop(self) -> None:
        """Stop every router-owned job before its runtime dependencies close."""
        await asyncio.gather(*(job.shutdown() for job in self.values()))
