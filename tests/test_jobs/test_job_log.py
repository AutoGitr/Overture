"""A run's progress log: numbered as published, persisted in batches, paged."""

lazy from datetime import UTC, datetime
lazy from typing import Any

lazy import pytest
lazy from sqlmodel import col, select

lazy from overture.db.models.job_result import JobLogLine, JobRun
lazy from overture.db.session import CHUNK_SIZE, Database
lazy from overture.domain import JobKind, JobOutcome
lazy from overture.jobs import results as job_results
lazy from overture.jobs import runner
lazy from overture.jobs.lifecycle import INTERRUPTED_MESSAGE, ManagedJobLifecycle
lazy from overture.jobs.progress_log import log_entry
lazy from overture.jobs.runner import run_managed_job
lazy from overture.jobs.tally import AssetsTally, JobTally
lazy from overture.schemas.base import StrictBaseModel
lazy from overture.schemas.job_log import LogServer
lazy from overture.utils.errors import NotFoundError
lazy from tests.helpers.runtime_helpers import JobProbe


class _Row(StrictBaseModel):
    row: int


async def _run(probe: JobProbe, database: Database, lines: int) -> None:
    async with run_managed_job(probe.context, AssetsTally(), database=database) as job:
        await job.started()
        await job.planned(lines)
        for index in range(lines):
            await job.report(
                JobOutcome.QUEUED, f"Movie {index} (poster)", "OvertureDB artwork"
            )


async def test_each_event_numbers_the_line_it_adds_and_the_log_is_paged(
    database: Database,
) -> None:
    probe = JobProbe(lifecycle=ManagedJobLifecycle(JobKind.ASSETS_ART))

    await _run(probe, database, 3)

    events = probe.publisher.payloads("assets.art.progress")
    run_id = events[0]["run_id"]
    assert [(e["run_id"], e["log_total"], e["log"] is not None) for e in events] == [
        (run_id, 0, False),
        (run_id, 1, True),
        (run_id, 2, True),
        (run_id, 3, True),
    ]
    assert [e["log_outcomes"] for e in events] == [
        {},
        {"Queued": 1},
        {"Queued": 2},
        {"Queued": 3},
    ]
    terminal = probe.terminal().payload.model_dump(mode="json")
    assert (terminal["run_id"], terminal["log_total"]) == (run_id, 3)

    page = await job_results.log_page(database, run_id, 1, 10)
    assert (page.total, page.offset) == (3, 1)
    assert [entry.target for entry in page.items] == [
        "Movie 1 (poster)",
        "Movie 2 (poster)",
    ]


async def test_a_line_summing_up_targets_counts_once_as_a_line_and_each_target(
    database: Database,
) -> None:
    probe = JobProbe(lifecycle=ManagedJobLifecycle(JobKind.ASSETS_ART))
    async with run_managed_job(probe.context, AssetsTally(), database=database) as job:
        await job.planned(95)
        await job.report(JobOutcome.NO_MATCH, "94 collections", "no entry", count=94)
        await job.report(JobOutcome.NO_MATCH, "Alien (poster)", "no entry")

    terminal = probe.terminal().payload.model_dump(mode="json")
    assert terminal["log_outcomes"] == {"No match": 2}
    assert terminal["log_targets"] == {"No match": 95}
    assert terminal["log_targets"].get("No match", 0) == 95
    page = await job_results.log_page(database, terminal["run_id"], 0, 10)
    assert [entry.count for entry in page.items] == [94, 1]


async def test_a_failed_run_ends_its_persisted_log_on_the_error(
    database: Database,
) -> None:
    probe = JobProbe(lifecycle=ManagedJobLifecycle(JobKind.SYNC))

    async with run_managed_job(probe.context, JobTally(), database=database):
        raise OSError("disk gone")

    terminal = probe.terminal().payload.model_dump(mode="json")
    page = await job_results.log_page(database, terminal["run_id"], 0, 10)
    assert [entry.format() for entry in page.items] == [
        "Error Library sync - disk gone"
    ]
    assert terminal["log_total"] == 1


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
    monkeypatch.setattr(runner, "_PROGRESS_SUMMARY_INTERVAL", float("inf"))
    probe = JobProbe(lifecycle=ManagedJobLifecycle(JobKind.ASSETS_ART))

    await _run(probe, database, CHUNK_SIZE + 10)

    # Started, then one write per full batch, then the rest with the terminal event.
    assert written == [0, CHUNK_SIZE, 10]
    terminal = probe.terminal().payload.model_dump(mode="json")
    page = await job_results.log_page(database, terminal["run_id"], CHUNK_SIZE, 50)
    assert page.total == CHUNK_SIZE + 10
    assert len(page.items) == 10


async def test_a_quiet_run_pages_every_line_it_announced_before_writing_it(
    monkeypatch: pytest.MonkeyPatch, database: Database
) -> None:
    # The batch waits for an event that a quiet run does not send.
    monkeypatch.setattr(runner, "_PROGRESS_SUMMARY_INTERVAL", float("inf"))
    probe = JobProbe(lifecycle=ManagedJobLifecycle(JobKind.ASSETS_ART))

    async with run_managed_job(probe.context, AssetsTally(), database=database) as job:
        await job.started()
        await job.planned(3)
        for index, outcome in enumerate(
            (JobOutcome.QUEUED, JobOutcome.ERROR, JobOutcome.QUEUED)
        ):
            await job.report(outcome, f"Movie {index}", "reason")
        run_id = probe.publisher.payloads("assets.art.progress")[-1]["run_id"]
        async with database.read_session() as session:
            run = await session.get(JobRun, run_id)
        assert run is not None
        assert run.log_total == 0

        live = await job_results.log_page(database, run_id, 1, 10)
        errors = await job_results.log_page(
            database, run_id, 0, 10, outcomes=frozenset({JobOutcome.ERROR})
        )

    assert (live.total, [entry.target for entry in live.items]) == (
        3,
        ["Movie 1", "Movie 2"],
    )
    assert (errors.total, [entry.target for entry in errors.items]) == (1, ["Movie 1"])
    written = await job_results.log_page(database, run_id, 0, 10)
    assert [entry.target for entry in written.items] == [
        "Movie 0",
        "Movie 1",
        "Movie 2",
    ]


async def test_a_new_run_replaces_the_earlier_runs_of_its_kind(
    database: Database,
) -> None:
    async def persist(run_id: str, kind: JobKind) -> None:
        await job_results.persist(
            database,
            run_id=run_id,
            kind=kind,
            started_at=datetime(2026, 1, 1, tzinfo=UTC),
            event=f"{kind.event_prefix}.started",
            summary={},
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
        run_id="run-1",
        kind=JobKind.SYNC,
        started_at=datetime(2026, 1, 1, tzinfo=UTC),
        event="sync.progress",
        summary={"log_total": 1, "log_outcomes": {"Added": 1}},
        results=[],
        log=[log_entry(JobOutcome.ADDED, "Alien", "new")],
    )

    await job_results.interrupt_unfinished(database)

    page = await job_results.log_page(database, "run-1", 0, 10)
    assert [entry.reason for entry in page.items] == ["new", INTERRUPTED_MESSAGE]
    [run] = (await job_results.latest_runs(database)).values()
    assert run.summary["log_total"] == 2
    assert run.summary["log_outcomes"] == {"Added": 1, "Skipped": 1}


async def test_a_cleared_run_has_no_log_to_page(database: Database) -> None:
    await job_results.persist(
        database,
        run_id="run-1",
        kind=JobKind.SYNC,
        started_at=datetime(2026, 1, 1, tzinfo=UTC),
        event="sync.completed",
        summary={},
        results=[],
        log=[],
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
        run_id="run-1",
        kind=JobKind.SYNC,
        started_at=datetime(2026, 1, 1, tzinfo=UTC),
        event="sync.completed",
        summary={},
        results=[],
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
        run_id="run-1",
        kind=JobKind.SYNC,
        started_at=datetime(2026, 1, 1, tzinfo=UTC),
        event="sync.completed",
        summary={},
        results=[],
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


async def test_results_a_failed_write_did_not_keep_are_written_next_time() -> None:
    tally = AssetsTally()
    tally.collect(_Row(row=1))
    batch = tally.drain_results()
    tally.collect(_Row(row=2))

    tally.restore_results(batch)

    assert tally.drain_results() == [_Row(row=1), _Row(row=2)]
