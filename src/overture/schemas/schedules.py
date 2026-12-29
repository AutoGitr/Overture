"""Schemas for saved Assets and sync schedules."""

lazy from datetime import datetime
lazy from typing import Annotated, Literal, Self

lazy from pydantic import Field, model_validator

lazy from overture.domain import ScheduleKind
lazy from overture.schemas.asset_runs import AssetsRequest
lazy from overture.schemas.base import StrictBaseModel
lazy from overture.schemas.sync import IncrementalSyncState, SyncScheduleConfig
lazy from overture.schemas.validators import CronExpression, DisplayName

#: ``queued`` waits behind another schedule of its kind; ``waiting`` has
#: started but waits for a job slot or for the library gate.
type ScheduleRunStatus = Literal["idle", "queued", "waiting", "running"]


class _ScheduleWriteBase(StrictBaseModel):
    """The name and timing every schedule is saved with."""

    name: DisplayName
    enabled: bool = True
    cron_expression: CronExpression


class AssetsScheduleWrite(_ScheduleWriteBase):
    """Create or update a saved assets schedule."""

    kind: Literal[ScheduleKind.ASSETS]
    config: AssetsRequest

    @model_validator(mode="after")
    def validate_schedule_scope(self) -> Self:
        """Sidebar snapshots are only available for immediate runs."""
        if self.config.item_ids is not None:
            raise ValueError(
                "Scheduled assets require libraries, collections or collection groups"
            )
        return self


class SyncScheduleWrite(_ScheduleWriteBase):
    """Create or update a saved sync schedule."""

    kind: Literal[ScheduleKind.SYNC]
    config: SyncScheduleConfig


type ScheduleWrite = Annotated[
    AssetsScheduleWrite | SyncScheduleWrite, Field(discriminator="kind")
]


class ScheduleRunSummary(StrictBaseModel):
    """What a schedule's last run did: how long it took and what it counted."""

    duration_seconds: float | None = None
    #: Counter names and values in the order they are shown; zeros are left out.
    counts: dict[str, int] = Field(default_factory=dict[str, int])
    failed: bool = False


class _ScheduleReadBase(StrictBaseModel):
    """What every saved schedule says besides what it runs."""

    id: int
    name: str
    enabled: bool
    cron_expression: str
    next_run: datetime | None = None
    created_at: datetime
    updated_at: datetime
    last_run_at: datetime | None = None
    last_run: ScheduleRunSummary | None = None
    run_status: ScheduleRunStatus = "idle"
    waiting_for: str | None = Field(
        default=None,
        description="What a queued or waiting run is waiting for.",
    )


class AssetsScheduleRead(_ScheduleReadBase):
    """A saved assets schedule."""

    kind: Literal[ScheduleKind.ASSETS]
    config: AssetsRequest


class SyncScheduleRead(_ScheduleReadBase):
    """A saved sync schedule."""

    kind: Literal[ScheduleKind.SYNC]
    config: SyncScheduleConfig
    state: IncrementalSyncState


type ScheduleRead = Annotated[
    AssetsScheduleRead | SyncScheduleRead, Field(discriminator="kind")
]
