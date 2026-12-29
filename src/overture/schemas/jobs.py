"""What every event of a background run says about the run."""

lazy from datetime import datetime

lazy from pydantic import Field

lazy from overture.domain import JobKind, JobOutcome, LifecycleStatus
lazy from overture.schemas.audit import AuditResult
lazy from overture.schemas.base import PublicText, StrictBaseModel
lazy from overture.schemas.job_log import JobLogEntry
lazy from overture.schemas.renamer import AssetIssue

#: What a run that looks for problems finds: an audit, or a Renamer scan.
type Finding = AuditResult | AssetIssue


class JobEvent(StrictBaseModel):
    """One step of a background run, with all the run's figures at that step."""

    kind: JobKind
    status: LifecycleStatus
    error: PublicText | None = Field(default=None, description="Why the run failed.")
    run_id: str = Field(
        description="The persisted run whose log and findings the job pages."
    )
    started_at: datetime
    finished_at: datetime | None = None
    done: int = Field(default=0, description="Targets the run has finished with.")
    total: int | None = Field(
        default=None,
        description="Targets the run will report on; unset while it plans.",
    )
    read: int = Field(
        default=0,
        description="Targets the run has read so far while it plans its work.",
    )
    settled: int = Field(
        default=0, description="Queued downloads that have ended, saved or failed."
    )
    results_total: int = Field(
        default=0, description="Findings the run has collected so far."
    )
    log: JobLogEntry | None = Field(
        default=None, description="The entry this event adds to the job's log."
    )
    schedule: str | None = Field(
        default=None,
        description="The saved schedule that started the run; none if started by hand.",
    )
    log_outcomes: dict[JobOutcome, int] = Field(
        default_factory=dict[JobOutcome, int],
        description="The run's log lines per outcome, with the one this event adds.",
    )
    log_targets: dict[JobOutcome, int] = Field(
        default_factory=dict[JobOutcome, int],
        description="The targets the run's log lines name per outcome, with the "
        "ones this event adds; a line can sum up several.",
    )
    log_servers: dict[int, dict[JobOutcome, int]] = Field(
        default_factory=dict[int, dict[JobOutcome, int]],
        description="The run's log lines about each media server, by its "
        "number and outcome, with the one this event adds.",
    )
    results: list[Finding] = Field(
        default_factory=list[Finding],
        description="The findings of an audit or a Renamer scan this event adds.",
    )
