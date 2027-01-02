"""A run's progress log: numbered as published, persisted in batches, paged."""

lazy from typing import Any

lazy import pytest
lazy from sqlmodel import col, select

lazy from overture.db.models.job_result import JobLogLine, JobRun
lazy from overture.db.session import CHUNK_SIZE, Database
lazy from overture.domain import JobKind, JobOutcome
lazy from overture.jobs import results as job_results
lazy from overture.jobs import runner
lazy from overture.jobs.lifecycle import INTERRUPTED_MESSAGE
lazy from overture.jobs.progress_log import log_entry
lazy from overture.jobs.runner import ManagedJob
lazy from overture.schemas.base import StrictBaseModel
lazy from overture.schemas.job_log import LogServer
lazy from overture.utils.errors import NotFoundError
lazy from tests.helpers.runtime_helpers import JobProbe, job_event, scan_issue


class _Row(StrictBaseModel):
    row: int


async def _queue(job: ManagedJob, lines: int) -> None:
    await job.planned(lines)
    for index in range(lines):
        await job.report(
            JobOutcome.QUEUED, f"Movie {index} (poster)", "OvertureDB artwork"
        )


async def test_each_event_numbers_the_line_it_adds_and_the_log_is_paged(
    database: Database,
) -> None:
    probe = JobProbe(JobKind.ASSETS_ART, database)

    await probe.run(_queue, 3)

    events = probe.publisher.payloads("assets_art.progress")
    run_id = events[0]["run_id"]
    assert [(e["run_id"], e["log_outcomes"], e["log"] is None) for e in events] == [
        (run_id, {}, True),
        (run_id, {"Queued": 1}, False),
        (run_id, {"Queued": 2}, False),
        (run_id, {"Queued": 3}, False),
    ]
    terminal = probe.terminal().model_dump(mode="json")
    assert (terminal["run_id"], terminal["log_outcomes"]) == (run_id, {"Queued": 3})

    page = await job_results.log_page(database, run_id, 1, 10)
    assert (page.total, page.offset) == (3, 1)
    assert [entry.target for entry in page.items] == [
        "Movie 1 (poster)",
        "Movie 2 (poster)",
    ]


async def test_a_line_summing_up_targets_counts_once_as_a_line_and_each_target(
    database: Database,
) -> None:
    probe = JobProbe(JobKind.ASSETS_ART, database)

    async def body(job: ManagedJob) -> None:
        await job.planned(95)
        await job.report(JobOutcome.NO_MATCH, "94 collections", "no entry", count=94)
        await job.report(JobOutcome.NO_MATCH, "Alien (poster)", "no entry")

    await probe.run(body)

    terminal = probe.terminal().model_dump(mode="json")
    assert terminal["log_outcomes"] == {"No match": 2}
    assert terminal["log_targets"] == {"No match": 95}
    assert terminal["log_targets"].get("No match", 0) == 95
    page = await job_results.log_page(database, terminal["run_id"], 0, 10)
    assert [entry.count for entry in page.items] == [94, 1]


async def test_a_failed_run_ends_its_persisted_log_on_the_error(
    database: Database,
) -> None:
    probe = JobProbe(JobKind.SYNC, database)

    async def body(_job: ManagedJob) -> None:
        raise OSError("disk gone")

    await probe.run(body)

    terminal = probe.terminal().model_dump(mode="json")
    page = await job_results.log_page(database, terminal["run_id"], 0, 10)
    assert [entry.format() for entry in page.items] == [
        "Error Library sync - disk gone"
    ]
    assert terminal["log_outcomes"] == {"Error": 1}


async def test_log_lines_are_written_in_batches(
    monkeypatch: pytest.MonkeyPatch, database: Database
) -> None:
    written: list[int] = []
    persist = job_results.persist

    async def counting(*args: Any, **kwargs: Any) -> None:
        written.append(len(kwargs["log"]))
        await persist(*args, **kwargs)

    monkeypatch.setattr(runner.job_results, "persist", counting)
    # Only full batches and the terminal event write, however long the run takes.
    monkeypatch.setattr(runner, "_WRITE_INTERVAL", float("inf"))
    probe = JobProbe(JobKind.ASSETS_ART, database)

    await probe.run(_queue, CHUNK_SIZE + 10)

    # Started, then one write per full batch, then the rest with the terminal event.
    assert written == [0, CHUNK_SIZE, 10]
    terminal = probe.terminal().model_dump(mode="json")
    page = await job_results.log_page(database, terminal["run_id"], CHUNK_SIZE, 50)
    assert page.total == CHUNK_SIZE + 10
    assert len(page.items) == 10


async def test_a_running_jobs_log_can_be_written_up_to_its_last_line(
    monkeypatch: pytest.MonkeyPatch, database: Database
) -> None:
    # The batch waits for an event that a quiet run does not send.
    monkeypatch.setattr(runner, "_WRITE_INTERVAL", float("inf"))
    probe = JobProbe(JobKind.ASSETS_ART, database)
    pages: list[list[str]] = []

    async def body(job: ManagedJob) -> None:
        async def read() -> None:
            page = await job_results.log_page(database, job.run_id, 0, 10)
            pages.append([entry.target for entry in page.items])

        await job.flush()
        for title in ("Alien", "Heat"):
            await job.report(JobOutcome.QUEUED, title, "reason")
        await read()
        await job.flush()
        await read()
        await job.report(JobOutcome.QUEUED, "Ran", "reason")

    await probe.run(body)

    assert pages == [[], ["Alien", "Heat"]]
    page = await job_results.log_page(database, probe.terminal().run_id, 0, 10)
    assert [entry.target for entry in page.items] == ["Alien", "Heat", "Ran"]


async def test_findings_are_announced_at_once_and_written_in_batches(
    monkeypatch: pytest.MonkeyPatch, database: Database
) -> None:
    written: list[int] = []
    persist = job_results.persist

    async def counting(*args: Any, **kwargs: Any) -> None:
        written.append(len(kwargs["results"]))
        await persist(*args, **kwargs)

    monkeypatch.setattr(runner.job_results, "persist", counting)
    monkeypatch.setattr(runner, "_WRITE_INTERVAL", float("inf"))
    probe = JobProbe(JobKind.RENAMER, database)

    async def body(job: ManagedJob) -> None:
        for number in range(CHUNK_SIZE + 2):
            job.collect(scan_issue(f"/{number}.jpg", "/poster.jpg"))
            await job.progress()

    await probe.run(body)

    # Started, then a full batch, then the rest with the terminal event.
    assert written == [0, CHUNK_SIZE, 2]


async def test_a_new_run_replaces_the_earlier_runs_of_its_kind(
    database: Database,
) -> None:
    async def persist(run_id: str, kind: JobKind) -> None:
        await job_results.persist(
            database,
            job_event(f"{kind}.started", {"run_id": run_id}),
            results=[_Row(row=1)],
            log=[log_entry(JobOutcome.STARTED, "Run", "x")],
        )

    await persist("old", JobKind.SYNC)
    await persist("other", JobKind.ASSETS_ART)
    await persist("new", JobKind.SYNC)

    async with database.read_session() as session:
        runs = (await session.exec(select(JobRun.id).order_by(col(JobRun.id)))).all()
        lines = (await session.exec(select(JobLogLine.run_id))).all()
    assert runs == ["new", "other"]
    assert sorted(lines) == ["new", "other"]


async def test_an_interrupted_run_ends_its_log_on_the_interruption(
    database: Database,
) -> None:
    await job_results.persist(
        database,
        job_event(
            "sync.progress",
            {"run_id": "run-1", "log_outcomes": {"Added": 1}},
        ),
        log=[log_entry(JobOutcome.ADDED, "Alien", "new")],
    )

    await job_results.interrupt_unfinished(database)

    page = await job_results.log_page(database, "run-1", 0, 10)
    assert [entry.reason for entry in page.items] == ["new", INTERRUPTED_MESSAGE]
    [run] = (await job_results.latest_runs(database)).values()
    assert run.summary["log_outcomes"] == {"Added": 1, "Skipped": 1}


async def test_a_cleared_run_has_no_log_to_page(database: Database) -> None:
    await job_results.persist(
        database,
        job_event("sync.completed", {"run_id": "run-1"}),
    )
    async with database.write_session() as session:
        run = await session.get(JobRun, "run-1")
        assert run is not None
        run.cleared = True
        session.add(run)

    with pytest.raises(NotFoundError):
        await job_results.log_page(database, "run-1", 0, 10)


async def test_a_log_pages_by_outcome(
    database: Database,
) -> None:
    outcomes = ["Added", "Error", "Unchanged", "Added", "Error", "Added"]
    await job_results.persist(
        database,
        job_event("sync.completed", {"run_id": "run-1"}),
        log=[
            log_entry(JobOutcome(outcome), f"Movie {index}", "")
            for index, outcome in enumerate(outcomes)
        ],
    )

    page = await job_results.log_page(
        database,
        "run-1",
        1,
        2,
        outcomes=frozenset({JobOutcome.ADDED, JobOutcome.ERROR}),
    )

    assert (page.total, page.offset) == (5, 1)
    assert [entry.target for entry in page.items] == ["Movie 1", "Movie 3"]
    unfiltered = await job_results.log_page(database, "run-1", 4, 10)
    assert (unfiltered.total, [entry.target for entry in unfiltered.items]) == (
        6,
        ["Movie 4", "Movie 5"],
    )


async def test_a_log_leaves_out_the_lines_of_hidden_servers(
    database: Database,
) -> None:
    servers = (LogServer(1, "Plex"), None, LogServer(1, "Plex"))
    await job_results.persist(
        database,
        job_event("sync.completed", {"run_id": "run-1"}),
        log=[
            log_entry(JobOutcome.ADDED, f"Movie {index}", "", server=server)
            for index, server in enumerate(servers)
        ],
    )

    page = await job_results.log_page(
        database, "run-1", 0, 10, hidden_servers=frozenset({1})
    )

    assert (page.total, [entry.target for entry in page.items]) == (
        1,
        ["Movie 1"],
    )
