"""The named schedules people save for Assets runs and syncs.

Every change a client would show - a saved edit, a run queued, waiting,
running or finished - is announced as ``schedules.changed`` so open schedule
lists reload instead of going stale.
"""

lazy from collections.abc import Mapping
lazy from types import SimpleNamespace

lazy from pydantic import TypeAdapter
lazy from sqlmodel import col, func, select
lazy from sqlmodel.ext.asyncio.session import AsyncSession

lazy from overture.db.models.saved_schedule import SavedSchedule
lazy from overture.db.session import Database
lazy from overture.db.stored import stored_id
lazy from overture.domain import ScheduleKind
lazy from overture.media_servers.registry import ProviderRegistry
lazy from overture.repositories.saved_schedules import SavedScheduleRepository
lazy from overture.schemas.common import Status, StatusResponse
lazy from overture.schemas.schedules import ScheduleRead, ScheduleWrite
lazy from overture.services.schedules.runs import ScheduleRunner, ScheduleRuns
lazy from overture.services.schedules.scheduler import SchedulerService
lazy from overture.utils.errors import ConflictError, NotFoundError
lazy from overture.utils.time import utc_now
lazy from overture.ws.events import EventPublisher

_READ: TypeAdapter[ScheduleRead] = TypeAdapter(ScheduleRead)


class NamedSchedules:
    """Saves the schedules, registers their cron jobs and queues their runs."""

    def __init__(
        self,
        runners: Mapping[ScheduleKind, ScheduleRunner],
        *,
        provider_registry: ProviderRegistry,
        scheduler: SchedulerService,
        publisher: EventPublisher,
        database: Database,
    ) -> None:
        self._runs = {
            kind: ScheduleRuns(kind, run, changed=self._announce, database=database)
            for kind, run in runners.items()
        }
        self._provider_registry = provider_registry
        self._scheduler = scheduler
        self._publisher = publisher
        self._database = database

    @property
    def healthy(self) -> bool:
        """Whether queued runs are still being processed."""
        return all(runs.healthy for runs in self._runs.values())

    async def start(self) -> None:
        """Start running schedules and register every saved one."""
        for runs in self._runs.values():
            runs.start()
        async with self._database.read_session() as session:
            for schedule in await SavedScheduleRepository(session).named():
                self._register(schedule)

    async def stop(self) -> None:
        """Take no more runs; those in progress are cancelled."""
        for runs in self._runs.values():
            await runs.stop()

    async def wait_for_pending_runs(self) -> None:
        """Wait until every queued run has finished processing."""
        for runs in self._runs.values():
            await runs.wait_for_pending_runs()

    async def all(self) -> list[ScheduleRead]:
        """Return the saved schedules; without a media server, none that syncs."""
        async with self._database.read_session() as session:
            return [
                self._read(schedule)
                for schedule in await SavedScheduleRepository(session).named()
                if self._provider_registry.configured
                or schedule.kind is not ScheduleKind.SYNC
            ]

    async def create(self, body: ScheduleWrite) -> ScheduleRead:
        """Save a new schedule and register its cron job."""
        self._require_runnable(body.kind)
        async with self._database.write_session() as session:
            await _require_free_name(session, body)
            now = utc_now()
            schedule = SavedSchedule.model_validate(
                {**_columns(body), "created_at": now, "updated_at": now}
            )
            session.add(schedule)
            await session.flush()
        return self._saved(schedule)

    async def update(self, schedule_id: int, body: ScheduleWrite) -> ScheduleRead:
        """Replace a schedule's settings, keeping its run state."""
        self._require_runnable(body.kind)
        async with self._database.write_session() as session:
            schedule = await self._get(session, schedule_id)
            if schedule.kind is not body.kind:
                raise NotFoundError("Schedule not found")
            await _require_free_name(session, body, but=schedule_id)
            schedule.sqlmodel_update({**_columns(body), "updated_at": utc_now()})
            session.add(schedule)
            await session.flush()
        return self._saved(schedule)

    async def delete(self, schedule_id: int) -> StatusResponse:
        """Delete a schedule and its cron job."""
        async with self._database.write_session() as session:
            await session.delete(await self._get(session, schedule_id))
        self._scheduler.remove_job(_job_id(schedule_id))
        self._announce()
        return StatusResponse(status=Status.DELETED)

    async def run_now(self, schedule_id: int) -> StatusResponse:
        """Queue a schedule for immediate execution, even when disabled."""
        async with self._database.read_session() as session:
            schedule = await self._get(session, schedule_id)
        self._require_runnable(schedule.kind)
        self._runs[schedule.kind].enqueue(schedule_id, by_hand=True)
        return StatusResponse(status=Status.QUEUED)

    def _saved(self, schedule: SavedSchedule) -> ScheduleRead:
        self._register(schedule)
        self._announce()
        return self._read(schedule)

    def _register(self, schedule: SavedSchedule) -> None:
        """Run an enabled schedule at its times, and a disabled one at none."""
        schedule_id = stored_id(schedule)
        runs = self._runs[schedule.kind]

        async def enqueue() -> None:
            runs.enqueue(schedule_id, by_hand=False)

        self._scheduler.set_cron_job(
            _job_id(schedule_id),
            f"{schedule.kind.capitalize()} schedule {schedule_id}",
            enabled=schedule.enabled,
            func=enqueue,
            cron_expression=schedule.cron_expression,
        )

    def _require_runnable(self, kind: ScheduleKind) -> None:
        """Refuse a sync schedule while MEDIA_SERVERS=none."""
        if kind is ScheduleKind.SYNC:
            self._provider_registry.require_configured()

    async def _get(self, session: AsyncSession, schedule_id: int) -> SavedSchedule:
        schedule = await session.get(SavedSchedule, schedule_id)
        if schedule is None or schedule.kind not in self._runs:
            raise NotFoundError("Schedule not found")
        return schedule

    def _announce(self) -> None:
        self._publisher.publish("schedules.changed")

    def _read(self, schedule: SavedSchedule) -> ScheduleRead:
        schedule_id = stored_id(schedule)
        run_status, waiting_for = self._runs[schedule.kind].view(schedule_id)
        return _READ.validate_python(
            SimpleNamespace(
                **schedule.model_dump(),
                config=schedule.payload,
                last_run=schedule.last_run_summary or None,
                next_run=self._scheduler.next_run(_job_id(schedule_id)),
                run_status=run_status,
                waiting_for=waiting_for,
            ),
            from_attributes=True,
        )


async def _require_free_name(
    session: AsyncSession, body: ScheduleWrite, *, but: int | None = None
) -> None:
    """Refuse a name another schedule of the kind than *but* has, ignoring case."""
    named = select(SavedSchedule.id).where(
        col(SavedSchedule.kind) == body.kind,
        func.casefold(SavedSchedule.name) == body.name.casefold(),
        col(SavedSchedule.id) != but,
    )
    if (await session.exec(named)).first() is not None:
        raise ConflictError("A schedule with this name already exists")


def _columns(body: ScheduleWrite) -> dict[str, object]:
    """Return what a saved schedule stores of *body*."""
    return {
        **body.model_dump(exclude={"config"}),
        "payload": body.config.model_dump(mode="json"),
    }


def _job_id(schedule_id: int) -> str:
    return f"saved_schedule:{schedule_id}"
