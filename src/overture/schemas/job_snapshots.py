"""Result snapshot REST and WebSocket schemas."""

lazy from typing import Annotated

lazy from pydantic import Field

lazy from overture.domain import JobKind
lazy from overture.schemas.base import StrictBaseModel
lazy from overture.schemas.job_log import JobLogEntry
lazy from overture.schemas.validators import UniqueList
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


class FindingSelection(StrictBaseModel):
    """Findings of one run to act on, each named by its place in the run's results."""

    run_id: str
    findings: UniqueList[Annotated[int, Field(ge=0)]] = Field(min_length=1)


class JobSnapshotClearedEvent(StrictBaseModel):
    """Notify clients that a terminal popup snapshot was cleared."""

    kind: JobKind
