"""Publishing and logging the lifecycle events of jobs."""

lazy import logging
lazy from collections.abc import Awaitable, Callable, Mapping
lazy from dataclasses import dataclass
lazy from typing import Any, cast

lazy from pydantic_core import to_jsonable_python

lazy from .. import protocols
lazy from ..utils.time import format_duration, parse_utc_datetime
lazy from ..utils.types import JsonValue
lazy from .kinds import DownloadStatus, JobKind, LifecycleStatus
lazy from .progress_log import JobLogEntry, JobOutcome

logger = logging.getLogger(__name__)

#: Integer payload fields a run's end line does not list: the progress it
#: reports first, and the sizes of its persisted log and results.
_NOT_SUMMARISED = frozenset({"done", "total", "log_total", "results_total"})


def build_job_payload(
    kind: JobKind,
    status: LifecycleStatus | DownloadStatus,
    *,
    event_job_id: str | None = None,
    target: Mapping[str, JsonValue] | None = None,
    **payload: object,
) -> dict[str, JsonValue]:
    """Return a websocket payload with a stable top-level ``job`` envelope.

    Values may be schema models (a log entry, collected results); they become
    plain JSON here, so the payload can be published and stored alike.
    """
    job: dict[str, JsonValue] = {"kind": kind, "status": status}
    if event_job_id:
        job["id"] = event_job_id
    if target:
        job["target"] = dict(target)

    data = cast("dict[str, JsonValue]", to_jsonable_python(payload))
    error = data.pop("error", None)
    if isinstance(error, str) and error:
        job["error"] = {"message": error}
    data["job"] = job
    return data


@dataclass(slots=True, frozen=True)
class ManagedJobLifecycle:
    """What a managed job slot's events say about the job they come from."""

    kind: JobKind
    event_job_id: str | None = None
    target: Mapping[str, Any] | None = None


def label(name: str) -> str:
    """Return a run's name as the start of a sentence (``Library sync``)."""
    return f"{name[:1].upper()}{name[1:]}"


def _run_ending(status: LifecycleStatus, payload: Mapping[str, Any]) -> str:
    """Say how a run ended, how long it took, why it failed and what it counted."""
    text = status
    started = parse_utc_datetime(payload.get("started_at"))
    finished = parse_utc_datetime(payload.get("finished_at"))
    if started is not None and finished is not None:
        duration = format_duration((finished - started).total_seconds())
        text += (
            f" {'in' if status is LifecycleStatus.COMPLETED else 'after'} {duration}"
        )
    job: Mapping[str, Any] = payload.get("job") or {}
    if error := job.get("error"):
        text += f": {error['message']}"
    counts: list[str] = []
    if type(done := payload.get("done")) is int:
        total = payload.get("total")
        counts.append(f"{done}/{total} done" if type(total) is int else f"{done} done")
    targets: Mapping[str, int] = payload.get("log_targets") or {}
    counts += [
        f"{outcome.lower()} {count}"
        for outcome, count in targets.items()
        if count and outcome != JobOutcome.STARTED
    ]
    counts += [
        f"{key.replace('_', ' ')} {value}"
        for key, value in payload.items()
        if type(value) is int and value and key not in _NOT_SUMMARISED
    ]
    return f"{text} - {', '.join(counts)}" if counts else text


def log_job_event(
    name: str,
    status: LifecycleStatus,
    payload: Mapping[str, Any],
    *,
    exc: BaseException | None = None,
) -> None:
    """Write one lifecycle event of the run *name* to the container log.

    The run's start and end are one line each; the end line sums the run up.
    A progress entry is one line at its outcome's level, so the container log
    and the web UI tell the same story. A failed event's entry repeats the
    error its end line carries, so it is not written twice.
    """
    run = label(name)
    if status is LifecycleStatus.STARTED:
        logger.info("%s started", run)
    if (raw := payload.get("log")) is not None and status is not LifecycleStatus.FAILED:
        entry = JobLogEntry.model_validate(raw)
        logger.log(entry.outcome.log_level, "%s: %s", run, entry.format())
    if status.terminal:
        logger.log(
            logging.ERROR if status is LifecycleStatus.FAILED else logging.INFO,
            "%s %s",
            run,
            _run_ending(status, payload),
            exc_info=exc,
        )


async def publish_job_lifecycle(
    kind: JobKind,
    status: LifecycleStatus | DownloadStatus,
    *,
    publisher: protocols.EventPublisher,
    event_job_id: str | None = None,
    target: Mapping[str, Any] | None = None,
    save_snapshot: Callable[[str, dict[str, Any]], None] | None = None,
    save_resume_snapshot: Callable[[str, dict[str, Any]], None] | None = None,
    before_publish: Callable[[str, Any], None] | None = None,
    persist: Callable[[str, dict[str, Any]], Awaitable[None]] | None = None,
    **payload: Any,
) -> dict[str, Any]:
    """Publish a standard job lifecycle event with a stable job envelope."""
    event_payload = build_job_payload(
        kind,
        status,
        event_job_id=event_job_id,
        target=target,
        **payload,
    )
    resume_payload = (
        build_job_payload(
            kind,
            LifecycleStatus.PROGRESS,
            event_job_id=event_job_id,
            target=target,
            **payload,
        )
        if save_resume_snapshot is not None and status.running
        else None
    )

    if persist is not None:
        await persist(f"{kind.event_prefix}.{status}", event_payload)

    projected = False

    def update_projection(
        published_event: str, published_payload: dict[str, Any]
    ) -> None:
        nonlocal projected
        if projected:
            return
        projected = True
        if save_snapshot is not None:
            save_snapshot(published_event, published_payload)
        if save_resume_snapshot is not None and resume_payload is not None:
            save_resume_snapshot(
                f"{kind.event_prefix}.{LifecycleStatus.PROGRESS}", resume_payload
            )
        if before_publish is not None:
            before_publish(published_event, published_payload)

    try:
        await publisher.broadcast(
            f"{kind.event_prefix}.{status}",
            event_payload,
            before_publish=update_projection,
        )
    except Exception:
        logger.exception("Could not deliver the %s %s event", kind, status)
        update_projection(f"{kind.event_prefix}.{status}", event_payload)
    return event_payload
