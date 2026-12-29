"""What a run counts, collects and publishes, and what it writes when."""

lazy import asyncio
lazy import logging
lazy from types import SimpleNamespace
lazy from typing import Any

lazy import pytest
lazy from _pytest.logging import LogCaptureFixture

lazy from overture.db.session import Database
lazy from overture.domain import (
    JobKind,
    JobOutcome,
    LifecycleStatus,
    ServerAsset,
)
lazy from overture.jobs import runner
lazy from overture.jobs.lifecycle import log_job_event
lazy from overture.jobs.progress_log import log_entry
lazy from overture.jobs.runner import ManagedJob
lazy from overture.schemas.base import StrictBaseModel
lazy from overture.schemas.job_log import JobLogEntry
lazy from overture.schemas.jobs import JobEvent
lazy from overture.schemas.renamer import AssetIssue
lazy from tests.helpers.runtime_helpers import JobProbe, job_event


async def test_concurrent_progress_keeps_every_line_and_persists_before_completion(
    database: Database,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    probe = JobProbe(JobKind.ASSETS_ART, database)
    original_persist = runner.job_results.persist
    writing = asyncio.Event()
    release = asyncio.Event()
    stored: list[str] = []
    stored_at_end: list[str] = []

    async def persist(*args: Any, **kwargs: Any) -> None:
        if kwargs["log"] and not writing.is_set():
            writing.set()
            await release.wait()
        await original_persist(*args, **kwargs)
        stored.extend(line.target for line in kwargs["log"])

    original_publish = probe.publisher.publish

    def publish(event: str, payload: object = None) -> None:
        if isinstance(payload, JobEvent) and payload.status.terminal:
            stored_at_end.extend(stored)
        original_publish(event, payload)

    monkeypatch.setattr(runner.job_results, "persist", persist)
    monkeypatch.setattr(probe.publisher, "publish", publish)
    async with asyncio.timeout(5):

        async def body(job: ManagedJob) -> None:
            # Force this progress batch to flush while another publisher arrives.
            monkeypatch.setattr(runner, "_PROGRESS_SUMMARY_INTERVAL", 0)
            first = asyncio.create_task(job.report(JobOutcome.ADOPTED, "A", "kept"))
            await writing.wait()
            second = asyncio.create_task(
                job.report(JobOutcome.DOWNLOADED, "B", "saved")
            )
            await asyncio.sleep(0)
            release.set()
            await asyncio.gather(first, second)

        await probe.run(body)

    assert stored_at_end == ["A", "B"]
    progress = probe.publisher.payloads("assets_art.progress")
    assert [payload["log_outcomes"] for payload in progress] == [
        {"Adopted": 1},
        {"Adopted": 1, "Downloaded": 1},
    ]
    terminal = probe.terminal().model_dump(mode="json")
    assert (
        terminal["log_targets"].get("Adopted", 0),
        terminal["log_targets"].get("Downloaded", 0),
    ) == (1, 1)


def test_a_run_logs_its_start_its_entries_and_one_summary(
    caplog: LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG, logger="overture.jobs")
    started_at = "2026-01-01T00:00:00+00:00"

    def log(status: LifecycleStatus, **payload: Any) -> None:
        log_job_event(job_event(f"assets_art.{status}", payload))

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
                "error": "Disk gone",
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


async def test_completed_is_published_once_with_counters_and_timestamp(
    database: Database,
) -> None:
    probe = JobProbe(JobKind.ASSETS_ART, database)

    async def body(job: ManagedJob) -> None:
        await job.planned(2)
        await job.report(JobOutcome.QUEUED, "A", "queued", count=2)

    await probe.run(body)

    assert probe.names() == [
        "assets_art.started",
        "assets_art.progress",
        "assets_art.progress",
        "assets_art.completed",
    ]
    assert probe.publisher.payloads("assets_art.started")[0]["total"] is None
    assert probe.publisher.payloads("assets_art.progress")[0]["total"] == 2
    terminal = probe.terminal()
    payload = terminal.model_dump(mode="json")
    assert payload["done"] == 2
    assert payload["log_targets"] == {JobOutcome.QUEUED: 2}
    assert payload["finished_at"]
    assert [payload[name] for name in ("kind", "status", "error")] == [
        "assets_art",
        "completed",
        None,
    ]


async def test_report_counts_exactly_the_lines_it_logs(
    caplog: pytest.LogCaptureFixture,
    database: Database,
) -> None:
    """Each counter equals the lines starting with its outcome word."""
    probe = JobProbe(JobKind.ASSETS_ART, database)

    with caplog.at_level(logging.DEBUG, logger="overture.jobs"):

        async def body(job: ManagedJob) -> None:
            await job.report(JobOutcome.QUEUED, "A (poster)", "OvertureDB artwork")
            await job.report(JobOutcome.SKIPPED, "3 art slots", "saved", count=3)
            await job.report(
                JobOutcome.DOWNLOADED, "A (poster)", "written to disk", finished=False
            )
            await job.report(JobOutcome.ERROR, "B (poster)", "lookup failed")

        await probe.run(body)

    lines = [
        JobLogEntry.model_validate(payload["log"]).format()
        for name, payload in probe.events
        if name == "assets_art.progress" and payload.get("log")
    ]
    assert lines == [
        "Queued A (poster) - OvertureDB artwork",
        "Skipped 3 art slots - saved",
        "Downloaded A (poster) - written to disk",
        "Error B (poster) - lookup failed",
    ]
    assert probe.terminal().model_dump(mode="json")["log_targets"] == {
        JobOutcome.QUEUED: 1,
        JobOutcome.SKIPPED: 3,
        JobOutcome.DOWNLOADED: 1,
        JobOutcome.ERROR: 1,
    }
    assert probe.terminal().done == 5
    # The container log carries the same lines, word for word.
    logged = [record.getMessage() for record in caplog.records]
    assert [line for line in logged if line.startswith("Assets art run: ")] == [
        f"Assets art run: {line}" for line in lines
    ]
    assert [
        record.levelno for record in caplog.records if "Error B" in record.getMessage()
    ] == [logging.WARNING]


async def test_a_run_plans_its_total_once(database: Database) -> None:
    """The total is unknown while planning, then fixed for the rest of the run."""
    probe = JobProbe(JobKind.ASSETS_ART, database)

    async def body(job: ManagedJob) -> None:
        await job.planned(3)
        with pytest.raises(RuntimeError, match="planned once"):
            await job.planned(4)

    await probe.run(body)

    started, planned = (
        probe.publisher.payloads("assets_art.started")[0],
        probe.publisher.payloads("assets_art.progress")[0],
    )
    assert started["total"] is None
    assert planned["total"] == probe.terminal().model_dump(mode="json")["total"] == 3


async def test_a_run_publishes_what_it_has_read_until_it_plans(
    database: Database,
) -> None:
    """A run counts what it reads while its total is unknown, then plans it."""
    probe = JobProbe(JobKind.ASSETS_ART, database)

    async def body(job: ManagedJob) -> None:
        await job.read(2)
        await job.read(3)
        await job.planned(5)
        with pytest.raises(RuntimeError, match="before it plans"):
            await job.read(1)

    await probe.run(body)

    assert [
        (payload["read"], payload["total"])
        for payload in probe.publisher.payloads("assets_art.progress")
    ] == [(2, None), (5, None), (5, 5)]


async def test_each_event_carries_the_findings_since_the_last_one(
    database: Database,
) -> None:
    probe = JobProbe(JobKind.RENAMER, database)
    issues = [_issue().model_copy(update={"folder": folder}) for folder in "abc"]

    async def body(job: ManagedJob) -> None:
        for issue in issues[:2]:
            job.collect(issue)
            await job.progress()
        job.collect(issues[2])

    await probe.run(body)

    events = [
        *probe.publisher.payloads("renamer.progress"),
        probe.terminal().model_dump(mode="json"),
    ]
    assert [(event["results"], event["results_total"]) for event in events] == [
        ([issue.model_dump(mode="json")], number)
        for number, issue in enumerate(issues, start=1)
    ]
    stored = await runner.job_results.results(database, events[0]["run_id"])
    assert stored.items == [issue.model_dump(mode="json") for issue in issues]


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

    async def persist(_database: Database, event: JobEvent, **kwargs: Any) -> None:
        persisted.append((event.status, len(kwargs["results"])))

    monkeypatch.setattr(runner.job_results, "persist", persist)
    monkeypatch.setattr(runner, "time", SimpleNamespace(monotonic=lambda: clock[0]))

    probe = JobProbe(JobKind.RENAMER, database)

    async def body(job: ManagedJob) -> None:
        for _ in range(50):
            await job.progress()
        job.collect(_issue())
        await job.progress()
        await job.progress()
        clock[0] += 1.0
        await job.progress()

    await probe.run(body)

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

    async def body(job: ManagedJob) -> None:
        kept.clear()
        job.collect(first)
        with pytest.raises(OSError, match="disk full"):
            await job.progress()
        job.collect(second)

    await probe.run(body)

    assert kept[-1] == [first, second]
