"""JobTally and run_managed_job: the shared background-job lifecycle.

Five runners depend on this primitive to decide stopped/completed/failed and
to shape their payloads, so its contract is tested directly rather than only
through each runner.
"""

lazy import asyncio
lazy import logging
lazy from collections.abc import Callable
lazy from types import SimpleNamespace
lazy from typing import Any, override

lazy import pytest
lazy from _pytest.logging import LogCaptureFixture
lazy from sqlalchemy.exc import SQLAlchemyError

lazy from overture.db.session import Database
lazy from overture.domain import (
    JobKind,
    JobOutcome,
    LifecycleStatus,
    ServerAsset,
)
lazy from overture.jobs import runner
lazy from overture.jobs.lifecycle import log_job_event, publish_job_event
lazy from overture.jobs.progress_log import log_entry
lazy from overture.jobs.runner import run_managed_job
lazy from overture.jobs.tally import AssetsTally, FindingsTally, JobTally
lazy from overture.schemas.base import StrictBaseModel
lazy from overture.schemas.common import JobEnvelope
lazy from overture.schemas.job_log import JobLogEntry
lazy from overture.schemas.renamer import AssetIssue
lazy from overture.utils.errors import OvertureError
lazy from overture.utils.failures import UNEXPECTED_FAILURE
lazy from tests.helpers.publishers import NullEventPublisher
lazy from tests.helpers.runtime_helpers import JobProbe, job_event


class _Row(StrictBaseModel):
    """A collected result; the tally needs only a schema model."""

    id: int


async def test_concurrent_progress_keeps_every_line_and_persists_before_completion(
    database: Database,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    probe = JobProbe(JobKind.ASSETS_ART, database)
    original_persist = runner.job_results.persist
    writing = asyncio.Event()
    release = asyncio.Event()
    terminal_lines: list[str] = []

    async def persist(*args: Any, **kwargs: Any) -> None:
        if kwargs["log"] and not writing.is_set():
            writing.set()
            await release.wait()
        await original_persist(*args, **kwargs)

    original_broadcast = probe.publisher.broadcast

    async def broadcast(
        event: str,
        payload: Any = None,
        *,
        before_publish: Callable[[], None] | None = None,
    ) -> None:
        if event == "assets.art.completed":
            page = await runner.job_results.log_page(database, payload.run_id, 0, 100)
            terminal_lines.extend(entry.target for entry in page.items)
        await original_broadcast(event, payload, before_publish=before_publish)

    monkeypatch.setattr(runner.job_results, "persist", persist)
    monkeypatch.setattr(probe.publisher, "broadcast", broadcast)
    async with asyncio.timeout(5):
        async with run_managed_job(probe.context, _tally()) as job:
            await job.started()
            # Force this progress batch to flush while another publisher arrives.
            monkeypatch.setattr(job.context.persistence, "_summarised_at", None)
            first = asyncio.create_task(job.report(JobOutcome.ADOPTED, "A", "kept"))
            await writing.wait()
            second = asyncio.create_task(
                job.report(JobOutcome.DOWNLOADED, "B", "saved")
            )
            await asyncio.sleep(0)
            release.set()
            await asyncio.gather(first, second)

    assert terminal_lines == ["A", "B"]
    progress = probe.publisher.payloads("assets.art.progress")
    assert [payload["log_outcomes"] for payload in progress] == [
        {"Adopted": 1},
        {"Adopted": 1, "Downloaded": 1},
    ]
    terminal = probe.terminal().payload.model_dump(mode="json")
    assert (
        terminal["log_targets"].get("Adopted", 0),
        terminal["log_targets"].get("Downloaded", 0),
    ) == (1, 1)


def _tally() -> AssetsTally:
    return AssetsTally()


def test_a_run_logs_its_start_its_entries_and_one_summary(
    caplog: LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG, logger="overture.jobs")
    started_at = "2026-01-01T00:00:00+00:00"

    def log(status: LifecycleStatus, **payload: Any) -> None:
        log_job_event(job_event(f"assets.art.{status}", payload))

    log(
        LifecycleStatus.STARTED,
        started_at=started_at,
        log=log_entry(JobOutcome.STARTED, "Matching", "planning 3 slots"),
    )
    log(
        LifecycleStatus.PROGRESS,
        done=1,
        total=3,
        log=log_entry(JobOutcome.QUEUED, "Movie (poster)", "OvertureDB artwork"),
    )
    log(
        LifecycleStatus.PROGRESS,
        done=2,
        total=3,
        log=log_entry(JobOutcome.ERROR, "Show (poster)", "lookup failed"),
    )
    log(
        LifecycleStatus.COMPLETED,
        started_at=started_at,
        finished_at="2026-01-01T00:01:12+00:00",
        done=3,
        total=3,
        log_targets={JobOutcome.QUEUED: 1, JobOutcome.ERROR: 1},
    )

    assert [(r.levelno, r.getMessage()) for r in caplog.records] == [
        (logging.INFO, "Assets art run started"),
        (logging.DEBUG, "Assets art run: Started Matching - planning 3 slots"),
        (logging.DEBUG, "Assets art run: Queued Movie (poster) - OvertureDB artwork"),
        (logging.WARNING, "Assets art run: Error Show (poster) - lookup failed"),
        (
            logging.INFO,
            "Assets art run completed in 1m 12s - 3/3 done, queued 1, error 1",
        ),
    ]


def test_a_failed_run_is_one_error_line(caplog: LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG, logger="overture.jobs")
    failure = OSError("disk gone")

    log_job_event(
        job_event(
            "sync.failed",
            {
                "started_at": "2026-01-01T00:00:00+00:00",
                "finished_at": "2026-01-01T00:00:03+00:00",
                "done": 4,
                "total": 10,
                "log_targets": {JobOutcome.ERROR: 1},
                "job": {"error": {"message": "Disk gone"}},
            },
        ),
        exc=failure,
    )

    [record] = caplog.records
    assert record.levelno == logging.ERROR
    assert record.getMessage() == (
        "Library sync failed after 3s: Disk gone - 4/10 done, error 1"
    )
    assert record.exc_info
    assert record.exc_info[1] is failure


def test_every_outcome_has_a_container_log_level() -> None:
    assert {
        outcome: log_entry(outcome, "Alien", "why").log_level for outcome in JobOutcome
    } == {
        JobOutcome.STARTED: logging.DEBUG,
        JobOutcome.ADDED: logging.INFO,
        JobOutcome.UPDATED: logging.INFO,
        JobOutcome.UNCHANGED: logging.DEBUG,
        JobOutcome.REMOVED: logging.INFO,
        JobOutcome.QUEUED: logging.DEBUG,
        JobOutcome.DOWNLOADED: logging.DEBUG,
        JobOutcome.ADOPTED: logging.DEBUG,
        JobOutcome.MATCHED: logging.DEBUG,
        JobOutcome.MISMATCH: logging.INFO,
        JobOutcome.CHECKED: logging.DEBUG,
        JobOutcome.NO_MATCH: logging.DEBUG,
        JobOutcome.SKIPPED: logging.DEBUG,
        JobOutcome.ERROR: logging.WARNING,
    }


# --- JobTally ----------------------------------------------------------------


def test_every_tally_reports_progress_and_no_outcome_counts() -> None:
    """Outcome counts come from the log alone; a tally keeps progress."""
    for tally in (JobTally(), AssetsTally(), FindingsTally()):
        assert {"done", "total"} <= set(tally.counters())
        assert not set(tally.counters()) & {"errors", "queued", "added"}


def test_a_tally_counts_every_declared_counter() -> None:
    tally = _tally()
    tally.done = 2

    assert tally.counters() == {"done": 2, "total": None, "read": 0, "settled": 0}


def test_collected_findings_are_drained_once_and_stay_counted() -> None:
    """Each event carries the findings new to it, and how many there are in all."""
    tally = FindingsTally()
    a, b, c = _Row(id=1), _Row(id=2), _Row(id=3)

    tally.collect(a)
    first = tally.drain_results()
    tally.collect(b, c)

    assert tally.counters()["results_total"] == 3
    assert (first, tally.drain_results(), tally.drain_results()) == ([a], [b, c], [])
    assert tally.counters()["results_total"] == 3


# --- run_managed_job ---------------------------------------------------------


async def test_completed_is_published_once_with_counters_and_timestamp(
    database: Database,
) -> None:
    probe = JobProbe(JobKind.ASSETS_ART, database)
    tally = _tally()

    async with run_managed_job(probe.context, tally) as job:
        await job.started()
        await job.planned(2)
        await job.report(JobOutcome.QUEUED, "A", "queued", count=2)

    assert probe.names() == [
        "assets.art.started",
        "assets.art.progress",
        "assets.art.progress",
        "assets.art.completed",
    ]
    assert probe.publisher.payloads("assets.art.started")[0]["total"] is None
    assert probe.publisher.payloads("assets.art.progress")[0]["total"] == 2
    terminal = probe.terminal()
    event = terminal.event
    payload = terminal.payload.model_dump(mode="json")
    assert event == "assets.art.completed"
    assert payload["done"] == 2
    assert payload["log_targets"] == {JobOutcome.QUEUED: 2}
    assert payload["finished_at"]
    assert payload["job"] == {
        "kind": "assets_art",
        "status": "completed",
        "error": None,
    }


async def test_report_counts_exactly_the_lines_it_logs(
    caplog: pytest.LogCaptureFixture,
    database: Database,
) -> None:
    """Each counter equals the lines starting with its outcome word."""
    probe = JobProbe(JobKind.ASSETS_ART, database)
    tally = _tally()

    with caplog.at_level(logging.DEBUG, logger="overture.jobs"):
        async with run_managed_job(probe.context, tally) as job:
            await job.started()
            await job.report(JobOutcome.QUEUED, "A (poster)", "OvertureDB artwork")
            await job.report(JobOutcome.SKIPPED, "3 art slots", "saved", count=3)
            await job.report(
                JobOutcome.DOWNLOADED, "A (poster)", "written to disk", finished=False
            )
            await job.report(JobOutcome.ERROR, "B (poster)", "lookup failed")

    lines = [
        JobLogEntry.model_validate(payload["log"]).format()
        for name, payload in probe.events
        if name == "assets.art.progress" and payload.get("log")
    ]
    assert lines == [
        "Queued A (poster) - OvertureDB artwork",
        "Skipped 3 art slots - saved",
        "Downloaded A (poster) - written to disk",
        "Error B (poster) - lookup failed",
    ]
    assert probe.terminal().payload.model_dump(mode="json")["log_targets"] == {
        JobOutcome.QUEUED: 1,
        JobOutcome.SKIPPED: 3,
        JobOutcome.DOWNLOADED: 1,
        JobOutcome.ERROR: 1,
    }
    assert tally.done == 5
    # The container log carries the same lines, word for word.
    logged = [record.getMessage() for record in caplog.records]
    assert [line for line in logged if line.startswith("Assets art run: ")] == [
        f"Assets art run: {line}" for line in lines
    ]
    assert [
        record.levelno for record in caplog.records if "Error B" in record.getMessage()
    ] == [logging.WARNING]


async def test_stopped_is_published_when_cancellation_was_requested(
    database: Database,
) -> None:
    probe = JobProbe(JobKind.ASSETS_ART, database, stop_requested=True)
    tally = _tally()

    async with run_managed_job(probe.context, tally) as job:
        assert job.stop_requested() is True

    payload = probe.terminal().payload.model_dump(mode="json")
    assert payload["job"]["status"] == "stopped"


async def test_failure_publishes_failed_counts_the_error_and_is_swallowed(
    database: Database,
) -> None:
    """A caught failure ends the job cleanly; the body's error does not escape."""
    probe = JobProbe(JobKind.ASSETS_ART, database)
    tally = _tally()

    async with run_managed_job(probe.context, tally):
        raise OvertureError("work blew up")

    payload = probe.terminal().payload.model_dump(mode="json")
    assert payload["job"]["status"] == "failed"
    assert payload["log_targets"] == {JobOutcome.ERROR: 1}
    assert payload["job"]["error"]["message"] == "work blew up"
    assert (
        JobLogEntry.model_validate(payload["log"]).format()
        == "Error Assets art run - work blew up"
    )


async def test_a_defect_fails_the_job_without_showing_its_message(
    caplog: pytest.LogCaptureFixture,
    database: Database,
) -> None:
    probe = JobProbe(JobKind.ASSETS_ART, database)
    async with run_managed_job(probe.context, _tally()):
        raise KeyError("bug")
    job = probe.terminal().payload.model_dump(mode="json")["job"]
    assert job["status"] == "failed"
    assert job["error"]["message"] == UNEXPECTED_FAILURE
    [logged] = [record for record in caplog.records if record.exc_info]
    assert logged.exc_info is not None
    assert logged.exc_info[0] is KeyError


async def test_a_database_error_is_shown_by_its_message(database: Database) -> None:
    probe = JobProbe(JobKind.ASSETS_ART, database)

    async with run_managed_job(probe.context, _tally()):
        raise SQLAlchemyError("rollback")

    assert probe.terminal().payload.model_dump(mode="json")["job"]["status"] == "failed"


async def test_a_run_plans_its_total_once(database: Database) -> None:
    """The total is unknown while planning, then fixed for the rest of the run."""
    probe = JobProbe(JobKind.ASSETS_ART, database)

    async with run_managed_job(probe.context, _tally()) as job:
        await job.started()
        await job.planned(3)
        with pytest.raises(RuntimeError, match="planned once"):
            await job.planned(4)

    started, planned = (
        probe.publisher.payloads("assets.art.started")[0],
        probe.publisher.payloads("assets.art.progress")[0],
    )
    assert started["total"] is None
    assert (
        planned["total"]
        == probe.terminal().payload.model_dump(mode="json")["total"]
        == 3
    )


async def test_a_run_publishes_what_it_has_read_until_it_plans(
    database: Database,
) -> None:
    """A run counts what it reads while its total is unknown, then plans it."""
    probe = JobProbe(JobKind.ASSETS_ART, database)

    async with run_managed_job(probe.context, _tally()) as job:
        await job.started()
        await job.read(2)
        await job.read(3)
        await job.planned(5)
        with pytest.raises(RuntimeError, match="before it plans"):
            await job.read(1)

    assert [
        (payload["read"], payload["total"])
        for payload in probe.publisher.payloads("assets.art.progress")
    ] == [(2, None), (5, None), (5, 5)]


async def test_each_event_carries_the_findings_since_the_last_one(
    database: Database,
) -> None:
    probe = JobProbe(JobKind.RENAMER, database)
    issues = [_issue().model_copy(update={"folder": folder}) for folder in "abc"]

    async with run_managed_job(probe.context, FindingsTally()) as job:
        for issue in issues[:2]:
            job.tally.collect(issue)
            await job.progress()
        job.tally.collect(issues[2])

    events = [
        *probe.publisher.payloads("renamer.progress"),
        probe.terminal().payload.model_dump(mode="json"),
    ]
    assert [(event["results"], event["results_total"]) for event in events] == [
        ([issue.model_dump(mode="json")], number)
        for number, issue in enumerate(issues, start=1)
    ]
    stored = await runner.job_results.results(database, events[0]["run_id"])
    assert stored.items == [issue.model_dump(mode="json") for issue in issues]


async def test_a_stopped_run_ends_on_the_stopped_status(database: Database) -> None:
    """The slot owns the one cancellation flag every runner reads."""
    probe = JobProbe(JobKind.SYNC, database, stop_requested=True)

    async with run_managed_job(probe.context, JobTally()) as job:
        assert job.stop_requested() is True

    assert (
        probe.terminal().payload.model_dump(mode="json")["job"]["status"] == "stopped"
    )


async def test_running_events_are_saved_as_resume_snapshots(database: Database) -> None:
    """A reconnecting client restores the latest progress, not the terminal one."""
    probe = JobProbe(JobKind.ASSETS_ART, database)
    tally = _tally()

    async with run_managed_job(probe.context, tally) as job:
        await job.started()
        await job.report(JobOutcome.QUEUED, "A", "working", finished=False)

    assert [snapshot.event for snapshot in probe.resume_snapshots] == [
        "assets.art.started",
        "assets.art.progress",
    ]
    # Terminal events are saved as the final snapshot instead.
    assert probe.terminal().event == "assets.art.completed"


def _issue() -> AssetIssue:
    return AssetIssue(
        folder="/",
        current_path="/a.jpg",
        current_filename="a.jpg",
        suggested_path="/poster.jpg",
        suggested_filename="poster.jpg",
        type=ServerAsset.POSTER,
        conflict=False,
        width=1000,
        height=1500,
        potential_false_positive=False,
    )


async def test_progress_without_new_results_is_persisted_at_most_once_a_second(
    monkeypatch: pytest.MonkeyPatch,
    database: Database,
) -> None:
    persisted: list[tuple[str, int]] = []
    clock = [100.0]

    async def persist(
        _database: Database, event: str, _published: JobEnvelope, **kwargs: Any
    ) -> None:
        persisted.append((event.rsplit(".", 1)[1], len(kwargs["results"])))

    monkeypatch.setattr(runner.job_results, "persist", persist)
    monkeypatch.setattr(runner, "time", SimpleNamespace(monotonic=lambda: clock[0]))

    probe = JobProbe(JobKind.RENAMER, database)
    async with run_managed_job(probe.context, FindingsTally()) as job:
        await job.started()
        for _ in range(50):
            await job.progress()
        job.tally.collect(_issue())
        await job.progress()
        await job.progress()
        clock[0] += 1.0
        await job.progress()

    assert persisted == [
        ("started", 0),
        ("progress", 1),
        ("progress", 0),
        ("completed", 0),
    ]


async def test_results_whose_event_failed_to_publish_are_published_with_the_next(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    persist = runner.job_results.persist
    kept: list[list[StrictBaseModel]] = []

    async def flaky(*args: Any, **kwargs: Any) -> None:
        if kwargs["results"] and not kept:
            kept.append([])
            raise OSError("disk full")
        kept.append(list(kwargs["results"]))
        await persist(*args, **kwargs)

    monkeypatch.setattr(runner.job_results, "persist", flaky)
    first, second = _issue(), _issue().model_copy(update={"folder": "/b"})
    probe = JobProbe(JobKind.RENAMER, database)
    async with run_managed_job(probe.context, FindingsTally()) as job:
        await job.started()
        kept.clear()
        job.tally.collect(first)
        with pytest.raises(OSError, match="disk full"):
            await job.progress()
        job.tally.collect(second)

    assert kept[-1] == [first, second]


class _BrokenHub(NullEventPublisher):
    """A hub that fails before or after it updates what new clients are shown."""

    def __init__(self, *, updates: bool) -> None:
        self._updates = updates

    @override
    async def broadcast(
        self,
        event: str,
        payload: Any = None,
        *,
        before_publish: Callable[[], None] | None = None,
    ) -> None:
        if self._updates and before_publish is not None:
            before_publish()
        raise RuntimeError("hub down")


@pytest.mark.parametrize("updates", [True, False])
async def test_an_undelivered_event_is_still_remembered(
    caplog: LogCaptureFixture, *, updates: bool
) -> None:
    remembered: set[str] = set()

    await publish_job_event(
        _BrokenHub(updates=updates),
        "sync.completed",
        job_event("sync.completed", {}),
        lambda: remembered.add("sync.completed"),
    )

    assert remembered == {"sync.completed"}
    assert "Could not deliver the sync.completed event" in caplog.text
