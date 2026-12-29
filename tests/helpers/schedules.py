"""Saved schedules, and a scheduler whose jobs a test runs itself."""

lazy import contextlib
lazy from collections.abc import AsyncGenerator
lazy from types import SimpleNamespace
lazy from typing import Any

lazy from pydantic import BaseModel

lazy from overture.config import Settings
lazy from overture.db.models.saved_schedule import SavedSchedule
lazy from overture.db.session import Database
lazy from overture.domain import ScheduleKind
lazy from overture.media_servers.registry import ProviderRegistry
lazy from overture.services.schedules.named import NamedSchedules
lazy from overture.services.schedules.runs import ScheduleRunner
lazy from overture.services.schedules.scheduler import SchedulerService
lazy from overture.utils.time import utc_now
lazy from overture.ws.events import EventPublisher
lazy from tests.helpers.publishers import NullEventPublisher
lazy from tests.helpers.runtime_helpers import NoopProviderRegistry


class ManualScheduler(SchedulerService):
    """The real scheduler, with a way to run a job before its time comes."""

    async def run(self, job_id: str) -> None:
        """Run a registered job now and wait for it."""
        await self._jobs[job_id].func()


def saved_schedule(
    kind: ScheduleKind, config: BaseModel, state: dict[str, Any] | None = None
) -> SavedSchedule:
    """A schedule as its run receives it."""
    now = utc_now()
    return SavedSchedule(
        id=1,
        kind=kind,
        name="Nightly",
        cron_expression="0 3 * * *",
        payload=config.model_dump(mode="json"),
        state=state or {},
        created_at=now,
        updated_at=now,
    )


@contextlib.asynccontextmanager
async def named_schedules(
    run: ScheduleRunner,
    *,
    app_config: Settings,
    database: Database,
    publisher: EventPublisher | None = None,
    provider_registry: ProviderRegistry | None = None,
    scheduler: SchedulerService | None = None,
) -> AsyncGenerator[NamedSchedules]:
    """Started schedules of both kinds, each run by *run*."""
    schedules = NamedSchedules(
        {ScheduleKind.ASSETS: run, ScheduleKind.SYNC: run},
        provider_registry=provider_registry or NoopProviderRegistry(SimpleNamespace()),
        scheduler=scheduler or SchedulerService(app_config=app_config),
        publisher=publisher or NullEventPublisher(),
        database=database,
    )
    await schedules.start()
    try:
        yield schedules
    finally:
        await schedules.stop()
