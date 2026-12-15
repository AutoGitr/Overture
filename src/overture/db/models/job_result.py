"""Durable run summaries, their progress logs and ordered scan/audit findings."""

lazy from datetime import datetime
lazy from typing import Any, ClassVar

lazy from sqlmodel import JSON, Field, Index, Relationship, SQLModel

lazy from overture.db.columns import enum_type, typed_columns
lazy from overture.domain import JobKind, JobOutcome


class JobRun(SQLModel, table=True):
    """One run of a background job, with its summary."""

    __tablename__: ClassVar[Any] = "job_runs"

    id: str = Field(primary_key=True)
    kind: JobKind = Field(index=True, sa_type=enum_type(JobKind))
    started_at: datetime
    finished_at: datetime | None = Field(default=None, index=True)
    event: str
    summary: dict[str, Any] = Field(default_factory=dict, sa_type=JSON)
    total: int = 0
    log_total: int = 0
    cleared: bool = False

    results: list["JobResult"] = Relationship(
        back_populates="run",
        cascade_delete=True,
        sa_relationship_kwargs={"lazy": "raise", "order_by": "JobResult.ordinal"},
    )
    log_lines: list["JobLogLine"] = Relationship(
        back_populates="run",
        cascade_delete=True,
        sa_relationship_kwargs={"lazy": "raise", "order_by": "JobLogLine.ordinal"},
    )


class JobResult(SQLModel, table=True):
    """One finding of a scan or audit run, in the order it was found."""

    __tablename__: ClassVar[Any] = "job_results"

    run_id: str = Field(primary_key=True, foreign_key="job_runs.id", ondelete="CASCADE")
    ordinal: int = Field(primary_key=True)
    payload: dict[str, Any] = Field(sa_type=JSON)

    run: "JobRun" = Relationship(
        back_populates="results",
        sa_relationship_kwargs={"lazy": "raise"},
    )


class JobLogLine(SQLModel, table=True):
    """One line of a run's progress log."""

    __tablename__: ClassVar[Any] = "job_log_lines"
    # Pages a run's log filtered by outcome or by media server.
    __table_args__ = (
        Index("ix_job_log_lines_run_outcome", "run_id", "outcome", "ordinal"),
        Index("ix_job_log_lines_run_server", "run_id", "server_id", "ordinal"),
    )

    run_id: str = Field(primary_key=True, foreign_key="job_runs.id", ondelete="CASCADE")
    ordinal: int = Field(primary_key=True)
    outcome: JobOutcome = Field(sa_type=enum_type(JobOutcome))
    #: The database's number of the media server the line is about.
    server_id: int | None = Field(
        default=None, foreign_key="media_servers.id", ondelete="SET NULL"
    )
    entry: dict[str, Any] = Field(sa_type=JSON)

    run: "JobRun" = Relationship(
        back_populates="log_lines",
        sa_relationship_kwargs={"lazy": "raise"},
    )


typed_columns(JobRun)
typed_columns(JobResult)
typed_columns(JobLogLine)
