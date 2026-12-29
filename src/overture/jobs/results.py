"""Durable lifecycle summaries, progress logs and findings for managed jobs."""

lazy from collections.abc import Sequence

lazy from sqlalchemy import ColumnElement
lazy from sqlmodel import col, delete, func, select
lazy from sqlmodel.ext.asyncio.session import AsyncSession

lazy from overture.db.models.job_result import JobLogLine, JobResult, JobRun
lazy from overture.db.session import Database
lazy from overture.domain import JobKind, JobOutcome, LifecycleStatus
lazy from overture.jobs.lifecycle import INTERRUPTED_MESSAGE
lazy from overture.jobs.progress_log import log_entry
lazy from overture.schemas.base import StrictBaseModel
lazy from overture.schemas.job_log import JobLogEntry
lazy from overture.schemas.job_snapshots import JobLogPage, JobResults
lazy from overture.schemas.jobs import JobEvent
lazy from overture.utils.errors import NotFoundError
lazy from overture.utils.text import sentence_case
lazy from overture.utils.time import utc_now

#: What a run streams to its own table rather than keeping in its summary.
STREAMED_KEYS = {"results"}


async def persist(
    database: Database,
    event: JobEvent,
    *,
    results: Sequence[StrictBaseModel] = (),
    log: Sequence[JobLogEntry] = (),
) -> None:
    """Write a run as its *event* leaves it, with one bounded batch.

    The *results* and *log* lines are appended to the run's own. A kind shows
    only its latest run, so the first write of a run deletes the kind's earlier
    ones with their logs and findings.
    """
    run_id, kind = event.run_id, event.kind
    # Serialised through their schemas, which redact, before the write lock.
    summary = event.model_dump(mode="json", exclude=STREAMED_KEYS)
    payloads = [result.model_dump(mode="json") for result in results]
    async with database.write_session() as session:
        run = await session.get(JobRun, run_id)
        if run is None:
            await session.exec(delete(JobRun).where(col(JobRun.kind) == kind))
            run = JobRun(
                id=run_id,
                kind=kind,
                started_at=event.started_at,
            )
            session.add(run)
            await session.flush()
        for entry in log:
            session.add(
                JobLogLine(
                    run_id=run_id,
                    ordinal=run.log_total,
                    outcome=entry.outcome,
                    server_id=entry.server_id,
                    entry=entry.model_dump(mode="json"),
                )
            )
            run.log_total += 1
        for result in payloads:
            session.add(
                JobResult(
                    run_id=run_id,
                    ordinal=run.total,
                    payload=result,
                )
            )
            run.total += 1
        run.finished_at = event.finished_at
        run.summary = summary
        session.add(run)


async def _visible_run(session: AsyncSession, run_id: str) -> JobRun:
    run = await session.get(JobRun, run_id)
    if run is None or run.cleared:
        raise NotFoundError("Job results are no longer available")
    return run


async def results(database: Database, run_id: str) -> JobResults:
    """Read every finding of a run, without retaining a session during delivery.

    Findings are acted on as a whole set, by selection or by kind, so they are
    delivered whole; a run holds at most one finding per file it examined.
    """
    async with database.read_session() as session:
        await _visible_run(session, run_id)
        rows = (
            await session.exec(
                select(JobResult)
                .where(JobResult.run_id == run_id)
                .order_by(col(JobResult.ordinal))
            )
        ).all()
        return JobResults(run_id=run_id, items=[row.payload for row in rows])


async def log_page(
    database: Database,
    run_id: str,
    offset: int,
    limit: int,
    *,
    outcomes: frozenset[JobOutcome] = frozenset(),
    hidden_servers: frozenset[int] = frozenset(),
) -> JobLogPage:
    """Read a stable page of a run's progress log, filtered when asked.

    Only lines of *outcomes* are listed when given, and none about a media
    server in *hidden_servers*. A filtered page counts *offset* and ``total``
    among the matching lines.
    """
    async with database.read_session() as session:
        run = await _visible_run(session, run_id)
        query = select(JobLogLine).where(JobLogLine.run_id == run_id)
        filters: list[ColumnElement[bool]] = []
        if outcomes:
            filters.append(col(JobLogLine.outcome).in_(outcomes))
        if hidden_servers:
            server = col(JobLogLine.server_id)
            filters.append(server.is_(None) | server.not_in(hidden_servers))
        if filters:
            query = query.where(*filters).offset(offset)
            total = (
                await session.exec(
                    select(func.count()).where(JobLogLine.run_id == run_id, *filters)
                )
            ).one()
        else:
            query = query.where(JobLogLine.ordinal >= offset)
            total = run.log_total
        rows = (
            await session.exec(query.order_by(col(JobLogLine.ordinal)).limit(limit))
        ).all()
        return JobLogPage(
            run_id=run_id,
            total=total,
            offset=offset,
            items=[JobLogEntry.model_validate(row.entry) for row in rows],
        )


async def latest_runs(database: Database) -> dict[JobKind, JobRun]:
    """Return each job kind's most recent run that was not cleared."""
    async with database.read_session() as session:
        runs = await session.exec(select(JobRun).order_by(col(JobRun.started_at)))
        latest = {run.kind: run for run in runs}
    return {kind: run for kind, run in latest.items() if not run.cleared}


async def interrupt_unfinished(database: Database) -> None:
    """Preserve available findings and report interruption after a restart.

    Each kind keeps only its latest run, so there are at most a few to mark.
    """
    async with database.write_session() as session:
        runs = (
            await session.exec(select(JobRun).where(col(JobRun.finished_at).is_(None)))
        ).all()
        finished_at = utc_now()
        for run in runs:
            run.finished_at = finished_at
            summary = dict(run.summary)
            summary["finished_at"] = finished_at.isoformat()
            summary["status"] = LifecycleStatus.STOPPED
            summary["error"] = INTERRUPTED_MESSAGE
            entry = log_entry(
                JobOutcome.SKIPPED,
                sentence_case(run.kind.label),
                INTERRUPTED_MESSAGE,
            ).model_dump(mode="json")
            session.add(
                JobLogLine(
                    run_id=run.id,
                    ordinal=run.log_total,
                    outcome=JobOutcome.SKIPPED,
                    entry=entry,
                )
            )
            run.log_total += 1
            summary["log"] = entry
            for key in ("log_outcomes", "log_targets"):
                counts: dict[str, int] = summary[key]
                summary[key] = {
                    **counts,
                    JobOutcome.SKIPPED: counts.get(JobOutcome.SKIPPED, 0) + 1,
                }
            run.summary = summary
            session.add(run)
