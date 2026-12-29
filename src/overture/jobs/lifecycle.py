"""Publishing and logging the lifecycle events of jobs."""

lazy import logging

lazy from overture.domain import JobOutcome, LifecycleStatus
lazy from overture.schemas.jobs import JobEvent
lazy from overture.utils.present import present
lazy from overture.utils.text import sentence_case
lazy from overture.utils.time import format_duration

#: Why a run the application stopped did not finish.
INTERRUPTED_MESSAGE = "Interrupted by application restart or shutdown"


logger = logging.getLogger(__name__)

#: Integer payload fields a run's end line does not list: the progress it
#: reports first, and the number of its findings.
_NOT_SUMMARISED = frozenset({"done", "total", "results_total"})


def _run_ending(event: JobEvent) -> str:
    """Say how a run ended, how long it took, why it failed and what it counted."""
    status = event.status
    finished_at = present(event.finished_at, "The end of a finished run")
    duration = format_duration((finished_at - event.started_at).total_seconds())
    took = "in" if status is LifecycleStatus.COMPLETED else "after"
    text = f"{status} {took} {duration}"
    if event.error is not None:
        text += f": {event.error}"
    counts = [] if event.total is None else [f"{event.done}/{event.total} done"]
    counts += [
        f"{outcome.lower()} {count}"
        for outcome, count in event.log_targets.items()
        if count and outcome != JobOutcome.STARTED
    ]
    counts += [
        f"{key.replace('_', ' ')} {value}"
        for key, value in event.model_dump().items()
        if type(value) is int and value and key not in _NOT_SUMMARISED
    ]
    return f"{text} - {', '.join(counts)}" if counts else text


def log_job_event(event: JobEvent, *, exc: BaseException | None = None) -> None:
    """Write one lifecycle event of a run to the container log.

    The run's start and end are one line each; the end line sums the run up.
    A progress entry is one line at its outcome's level, so the container log
    and the web UI tell the same story. A failed event's entry repeats the
    error its end line carries, so it is not written twice.
    """
    run, status = sentence_case(event.kind.label), event.status
    if status is LifecycleStatus.STARTED:
        logger.info("%s started", run)
    if event.log is not None and status is not LifecycleStatus.FAILED:
        logger.log(event.log.log_level, "%s: %s", run, event.log.format())
    if status.terminal:
        logger.log(
            logging.ERROR if status is LifecycleStatus.FAILED else logging.INFO,
            "%s %s",
            run,
            _run_ending(event),
            exc_info=exc,
        )
