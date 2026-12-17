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
    DownloadStatus,
    JobKind,
    JobOutcome,
    LifecycleStatus,
    ServerAsset,
)
lazy from overture.jobs import runner
lazy from overture.jobs.lifecycle import (
    ManagedJobLifecycle,
    log_job_event,
    publish_job_lifecycle,
)
lazy from overture.jobs.progress_log import log_entry
lazy from overture.jobs.runner import run_managed_job
lazy from overture.jobs.tally import (
    AssetsTally,
    AuditTally,
    JobTally,
    RenamerTally,
)
lazy from overture.schemas.base import StrictBaseModel
lazy from overture.schemas.common import JobEnvelope
lazy from overture.schemas.downloads import DownloadJobEvent
lazy from overture.schemas.job_log import JobLogEntry
lazy from overture.schemas.renamer import AssetIssue
lazy from overture.utils.errors import OvertureError
lazy from overture.utils.failures import UNEXPECTED_FAILURE
lazy from tests.helpers.publishers import NullEventPublisher
lazy from tests.helpers.runtime_helpers import JobProbe


class _Row(StrictBaseModel):
    """A collected result; the tally needs only a schema model."""

    id: int


async def test_concurrent_progress_keeps_every_line_and_persists_before_completion(
    database: Database,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    probe = JobProbe(lifecycle=ManagedJobLifecycle(JobKind.ASSETS_ART))
    original_persist = runner.job_results.persist
    writing = asyncio.Event()
    release = asyncio.Event()
    terminal_lines: list[str] = []

    async def persist(db: Database, **kwargs: Any) -> None:
        if kwargs["log"] and not writing.is_set():
            writing.set()
            await release.wait()
        await original_persist(db, **kwargs)

    original_broadcast = probe.publisher.broadcast

    async def broadcast(
        event: str,
        payload: Any = None,
        *,
        before_publish: Callable[[str, Any], None] | None = None,
    ) -> None:
        if event == "assets.art.completed":
            page = await runner.job_results.log_page(database, payload.run_id, 0, 100)
            terminal_lines.extend(entry.target for entry in page.items)
        await original_broadcast(event, payload, before_publish=before_publish)

    monkeypatch.setattr(runner.job_results, "persist", persist)
    monkeypatch.setattr(probe.publisher, "broadcast", broadcast)
    async with asyncio.timeout(5):
        async with run_managed_job(probe.context, _tally(), database=database) as job:
            await job.started()
            # Force this progress batch to flush while another publisher arrives.
            assert job.context.persistence is not None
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
    assert [payload["log_total"] for payload in progress] == [1, 2]
    terminal = probe.terminal().payload.model_dump(mode="json")
    assert (
        terminal["log_targets"].get("Adopted", 0),
        terminal["log_targets"].get("Downloaded", 0),
    ) == (1, 1)


def _tally() -> AssetsTally:
    return AssetsTally()


async def test_a_named_run_logs_its_start_its_entries_and_one_summary(
    caplog: LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG, logger="overture.jobs")
    started_at = "2026-01-01T00:00:00+00:00"

    async def publish(status: LifecycleStatus, **payload: object) -> None:
        event = await publish_job_lifecycle(
            JobKind.ASSETS_ART,
            status,
            JobEnvelope,
            publisher=NullEventPublisher(),
            payload=payload,
        )
        log_job_event("Assets art run", status, event)

    await publish(
        LifecycleStatus.STARTED,
        started_at=started_at,
        log=log_entry(JobOutcome.STARTED, "Matching", "planning 3 slots"),
    )
    await publish(
        LifecycleStatus.PROGRESS,
        done=1,
        total=3,
        log=log_entry(JobOutcome.QUEUED, "Movie (poster)", "OvertureDB artwork"),
    )
    await publish(
        LifecycleStatus.PROGRESS,
        done=2,
        total=3,
        log=log_entry(JobOutcome.ERROR, "Show (poster)", "lookup failed"),
    )
    await publish(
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


async def test_a_failed_run_is_one_error_line(caplog: LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG, logger="overture.jobs")
    failure = OSError("disk gone")

    event = await publish_job_lifecycle(
        JobKind.SYNC,
        LifecycleStatus.FAILED,
        JobEnvelope,
        publisher=NullEventPublisher(),
        payload={
            "started_at": "2026-01-01T00:00:00+00:00",
            "finished_at": "2026-01-01T00:00:03+00:00",
            "done": 4,
            "total": 10,
            "log_targets": {JobOutcome.ERROR: 1},
            "error": "Disk gone",
        },
    )
    log_job_event("library sync", LifecycleStatus.FAILED, event, exc=failure)

    [record] = caplog.records
    assert record.levelno == logging.ERROR
    assert record.getMessage() == (
        "Library sync failed after 3s: Disk gone - 4/10 done, error 1"
    )
    assert record.exc_info is not None
    assert record.exc_info[1] is failure


async def test_publishing_a_lifecycle_event_logs_nothing(
    caplog: LogCaptureFixture,
) -> None:
    """Per-item lifecycles, such as downloads, log their own outcome."""
    caplog.set_level(logging.DEBUG, logger="overture.jobs")

    for status in (
        DownloadStatus.STARTED,
        DownloadStatus.COMPLETED,
        DownloadStatus.FAILED,
    ):
        await publish_job_lifecycle(
            JobKind.DOWNLOAD,
            status,
            DownloadJobEvent,
            publisher=NullEventPublisher(),
            event_job_id="1",
            target={"target_type": "item", "media_item_id": 1, "job_type": "art"},
            payload={"error": "x"},
        )

    assert caplog.records == []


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
    for tally in (AssetsTally(), RenamerTally(), AuditTally()):
        assert {"done", "total"} <= set(tally.counters())
        assert not set(tally.counters()) & {"errors", "queued", "added"}


def test_as_payload_returns_every_declared_counter() -> None:
    tally = _tally()
    tally.done = 2

    assert tally.as_payload() == {"done": 2, "total": None, "read": 0, "settled": 0}


def test_as_payload_merges_extras_over_counters() -> None:
    """Runners layer per-event fields (a log line, a batch) onto the counters."""
    tally = _tally()

    payload = tally.as_payload({"log": "hello", "done": 99})

    assert payload["log"] == "hello"
    assert payload["done"] == 99


def test_collect_returns_only_the_newly_added_items() -> None:
    """Progress events carry each result once, not the whole list every time."""
    tally = AuditTally()

    a, b, c = _Row(id=1), _Row(id=2), _Row(id=3)
    assert tally.collect(a) == [a]
    assert tally.collect(b, c) == [b, c]
    assert tally.collected == [a, b, c]


def test_collect_with_no_items_returns_an_empty_batch() -> None:
    tally = RenamerTally()

    assert tally.collect() == []
    assert tally.as_payload()["issues_found"] == 0


def test_count_key_is_published_on_every_event_but_the_list_is_not() -> None:
    tally = AuditTally()
    rows = tally.collect(_Row(id=1), _Row(id=2))

    progress = tally.as_payload()
    terminal = tally.as_payload(include_collected=True)

    assert progress["results_found"] == 2
    assert "results" not in progress
    assert terminal["results"] == rows


def test_a_tally_without_a_collect_key_never_publishes_a_list() -> None:
    tally = _tally()

    assert tally.as_payload(include_collected=True) == tally.as_payload()


# --- run_managed_job ---------------------------------------------------------


async def test_completed_is_published_once_with_counters_and_timestamp() -> None:
    probe = JobProbe(lifecycle=ManagedJobLifecycle(JobKind.ASSETS_ART))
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
        "id": None,
        "target": None,
        "error": None,
    }


async def test_report_counts_exactly_the_lines_it_logs(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Each counter equals the lines starting with its outcome word."""
    probe = JobProbe(lifecycle=ManagedJobLifecycle(JobKind.ASSETS_ART))
    tally = _tally()

    with caplog.at_level(logging.DEBUG, logger="overture.jobs"):
        async with run_managed_job(probe.context, tally) as job:
            await job.started(total=0)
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


async def test_stopped_is_published_when_cancellation_was_requested() -> None:
    probe = JobProbe(
        lifecycle=ManagedJobLifecycle(JobKind.ASSETS_ART), stop_requested=True
    )
    tally = _tally()

    async with run_managed_job(probe.context, tally) as job:
        assert job.stop_requested() is True

    payload = probe.terminal().payload.model_dump(mode="json")
    assert payload["job"]["status"] == "stopped"


async def test_failure_publishes_failed_counts_the_error_and_is_swallowed() -> None:
    """A caught failure ends the job cleanly; the body's error does not escape."""
    probe = JobProbe(lifecycle=ManagedJobLifecycle(JobKind.ASSETS_ART))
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
) -> None:
    probe = JobProbe(lifecycle=ManagedJobLifecycle(JobKind.ASSETS_ART))
    async with run_managed_job(probe.context, _tally()):
        raise KeyError("bug")
    job = probe.terminal().payload.model_dump(mode="json")["job"]
    assert job["status"] == "failed"
    assert job["error"]["message"] == UNEXPECTED_FAILURE
    [logged] = [record for record in caplog.records if record.exc_info]
    assert logged.exc_info is not None
    assert logged.exc_info[0] is KeyError


async def test_a_database_error_is_shown_by_its_message() -> None:
    probe = JobProbe(lifecycle=ManagedJobLifecycle(JobKind.ASSETS_ART))

    async with run_managed_job(probe.context, _tally()):
        raise SQLAlchemyError("rollback")

    assert probe.terminal().payload.model_dump(mode="json")["job"]["status"] == "failed"


async def test_a_run_plans_its_total_once() -> None:
    """The total is unknown while planning, then fixed for the rest of the run."""
    probe = JobProbe(lifecycle=ManagedJobLifecycle(JobKind.ASSETS_ART))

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


async def test_a_run_publishes_what_it_has_read_until_it_plans() -> None:
    """A run counts what it reads while its total is unknown, then plans it."""
    probe = JobProbe(lifecycle=ManagedJobLifecycle(JobKind.ASSETS_ART))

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


async def test_terminal_extras_are_added_to_the_final_event_only() -> None:
    probe = JobProbe(lifecycle=ManagedJobLifecycle(JobKind.RENAMER))
    tally = RenamerTally()

    async with run_managed_job(
        probe.context,
        tally,
        terminal_extras=lambda t: {"total_folders": t.total},
    ) as job:
        tally.total = 5
        await job.report(JobOutcome.CHECKED, "Folder", "scanning", finished=False)

    progress = probe.publisher.payloads("renamer.progress")[0]
    assert progress["total_folders"] is None

    terminal = probe.terminal().payload.model_dump(mode="json")
    assert terminal["total_folders"] == 5


async def test_collected_results_reach_the_terminal_event_in_full() -> None:
    probe = JobProbe(lifecycle=ManagedJobLifecycle(JobKind.RENAMER))
    tally = RenamerTally()
    first_issue, second_issue = _issue(), _issue().model_copy(update={"folder": "/b"})

    async with run_managed_job(probe.context, tally) as job:
        await job.progress(issues=tally.collect(first_issue))
        await job.progress(issues=tally.collect(second_issue))

    first, second = probe.publisher.payloads("renamer.progress")
    expected = [issue.model_dump(mode="json") for issue in (first_issue, second_issue)]
    assert first["issues"] == expected[:1]
    assert second["issues"] == expected[1:]

    terminal = probe.terminal().payload.model_dump(mode="json")
    assert terminal["issues"] == expected
    assert terminal["issues_found"] == 2


async def test_a_stopped_run_ends_on_the_stopped_status() -> None:
    """The slot owns the one cancellation flag every runner reads."""
    probe = JobProbe(lifecycle=ManagedJobLifecycle(JobKind.SYNC), stop_requested=True)

    async with run_managed_job(probe.context, JobTally()) as job:
        assert job.stop_requested() is True

    assert (
        probe.terminal().payload.model_dump(mode="json")["job"]["status"] == "stopped"
    )


async def test_running_events_are_saved_as_resume_snapshots() -> None:
    """A reconnecting client restores the latest progress, not the terminal one."""
    probe = JobProbe(lifecycle=ManagedJobLifecycle(JobKind.ASSETS_ART))
    tally = _tally()

    async with run_managed_job(probe.context, tally) as job:
        await job.started(total=1)
        await job.report(JobOutcome.QUEUED, "A", "working", finished=False)

    assert [snapshot.event for snapshot in probe.resume_snapshots] == [
        "assets.art.progress",
        "assets.art.progress",
    ]
    # Terminal events are saved as the final snapshot instead.
    assert probe.terminal().event == "assets.art.completed"


async def test_started_publishes_only_what_the_runner_passes() -> None:
    """The started event must not gain a wall of zero counters."""
    probe = JobProbe(lifecycle=ManagedJobLifecycle(JobKind.ASSETS_ART))

    async with run_managed_job(probe.context, _tally()) as job:
        await job.started(total=7)

    payload = probe.publisher.payloads("assets.art.started")[0]
    assert payload["total"] == 7
    assert payload["settled"] is None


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

    async def persist(_database: Database, **kwargs: Any) -> None:
        persisted.append((kwargs["event"].rsplit(".", 1)[1], len(kwargs["results"])))

    monkeypatch.setattr(runner.job_results, "persist", persist)
    monkeypatch.setattr(runner, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    tally = RenamerTally()

    probe = JobProbe(lifecycle=ManagedJobLifecycle(JobKind.RENAMER))
    async with run_managed_job(probe.context, tally, database=database) as job:
        await job.started()
        for _ in range(50):
            await job.progress(issues=[])
        await job.progress(issues=tally.collect(_issue()))
        await job.progress(issues=[])
        clock[0] += 1.0
        await job.progress(issues=[])

    assert persisted == [
        ("started", 0),
        ("progress", 1),
        ("progress", 0),
        ("completed", 0),
    ]


async def test_results_whose_event_failed_to_publish_are_published_with_the_next(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    probe = JobProbe(lifecycle=ManagedJobLifecycle(JobKind.ASSETS_ART))
    persist = runner.job_results.persist
    kept: list[list[StrictBaseModel]] = []

    async def flaky(db: Database, **kwargs: Any) -> None:
        if kwargs["results"] and not kept:
            kept.append([])
            raise OSError("disk full")
        kept.append(list(kwargs["results"]))
        await persist(db, **kwargs)

    monkeypatch.setattr(runner.job_results, "persist", flaky)
    async with run_managed_job(probe.context, AssetsTally(), database=database) as job:
        await job.started()
        kept.clear()
        job.tally.collect(_Row(id=1))
        with pytest.raises(OSError, match="disk full"):
            await job.progress()
        job.tally.collect(_Row(id=2))

    assert kept[-1] == [_Row(id=1), _Row(id=2)]


class _BrokenHub(NullEventPublisher):
    """A hub that fails before or after it updates what new clients are shown."""

    def __init__(self, *, projects: bool) -> None:
        self._projects = projects

    @override
    async def broadcast(
        self,
        event: str,
        payload: Any = None,
        *,
        before_publish: Callable[[str, Any], None] | None = None,
    ) -> None:
        if self._projects and before_publish is not None:
            before_publish(event, payload)
        raise RuntimeError("hub down")


@pytest.mark.parametrize("projects", [True, False])
async def test_an_undelivered_event_still_updates_the_snapshot_once(
    caplog: LogCaptureFixture, *, projects: bool
) -> None:
    saved: list[str] = []

    event = await publish_job_lifecycle(
        JobKind.SYNC,
        LifecycleStatus.COMPLETED,
        JobEnvelope,
        publisher=_BrokenHub(projects=projects),
        save_snapshot=lambda name, _event: saved.append(name),
        payload={},
    )
    log_job_event("library sync", LifecycleStatus.COMPLETED, event)

    assert saved == ["sync.completed"]
    assert "Could not deliver" in caplog.text
