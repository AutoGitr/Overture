"""Result snapshot REST and WebSocket schemas."""

lazy from datetime import datetime

lazy from pydantic import Field

lazy from overture.domain import JobKind
lazy from overture.jobs.kinds import SnapshotClearStatus
lazy from overture.jobs.progress_log import JobLogEntry
lazy from overture.schemas.base import StrictBaseModel
lazy from overture.utils.types import JsonValue


class JobResults(StrictBaseModel):
    """Every finding of one retained scan or audit run, in the order found."""

    run_id: str
    items: list[dict[str, JsonValue]]


class JobLogPage(StrictBaseModel):
    """One ordered page of a run's progress log."""

    run_id: str
    total: int = Field(description="Lines the page's filter matches.")
    offset: int
    items: list[JobLogEntry]


class JobSnapshotClearResponse(StrictBaseModel):
    """Describe the outcome of a guarded snapshot clear request."""

    status: SnapshotClearStatus
    kind: JobKind
    finished_at: datetime


class JobSnapshotClearedEvent(StrictBaseModel):
    """Notify clients that a terminal popup snapshot was cleared."""

    kind: JobKind
    finished_at: datetime
