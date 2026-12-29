"""Server-owned popup result snapshot."""

lazy import asyncio
lazy from contextlib import AbstractAsyncContextManager
lazy from pathlib import Path

lazy import pytest
lazy from sqlmodel.ext.asyncio.session import AsyncSession

lazy from overture.config import Settings
lazy from overture.db.session import Database
lazy from overture.domain import JobKind, JobOutcome
lazy from overture.jobs import results as job_results
lazy from overture.jobs.runner import ManagedJob
lazy from overture.jobs.slot import JobSlot
lazy from overture.schemas.job_snapshots import FindingSelection
lazy from overture.schemas.renamer import (
    AssetIssue,
)
lazy from overture.services import job_snapshots
lazy from overture.utils.errors import ConflictError, NotFoundError
lazy from tests.helpers.publishers import NullEventPublisher
lazy from tests.helpers.runtime_helpers import (
    JobProbe,
    RecordingPublisher,
    finish_run,
    make_runtime,
    run_findings,
    scan_issue,
)


async def test_a_result_is_cleared_by_the_run_it_is_of(
    tmp_path: Path, *, app_config: Settings, database: Database
) -> None:
    events = RecordingPublisher()
    runtime = make_runtime(
        config_dir=tmp_path, events=events, app_config=app_config, database=database
    )
    shown = await finish_run(runtime.jobs[JobKind.RENAMER], database)
    snapshots = runtime.job_snapshots()

    with pytest.raises(NotFoundError):
        await snapshots.clear("another-run")
    assert events.events == []

    await snapshots.clear(shown.run_id)
    assert events.events == [("job.snapshot.cleared", {"kind": JobKind.RENAMER})]
    with pytest.raises(NotFoundError):
        await snapshots.results(shown.run_id)


def _issues(count: int) -> list[AssetIssue]:
    return [
        scan_issue(f"/media/{index}.jpg", "/media/poster.jpg") for index in range(count)
    ]


async def test_chosen_findings_are_the_ones_stored_at_their_places(
    database: Database,
) -> None:
    slot = JobSlot(JobKind.RENAMER, NullEventPublisher(), database=database)
    issues = _issues(5)
    run_id = (await finish_run(slot, database, *issues)).run_id

    async def choose(run_id: str, *findings: int) -> dict[int, AssetIssue]:
        chosen = FindingSelection(run_id=run_id, findings=list(findings))
        return await job_snapshots.chosen_findings(
            slot, chosen, AssetIssue, database=database
        )

    assert await choose(run_id, 4, 0) == {4: issues[4], 0: issues[0]}
    with pytest.raises(ConflictError, match="reopen the popup"):
        await choose(run_id, 0, 5)
    await finish_run(slot, database, *issues)
    with pytest.raises(ConflictError, match="reopen the popup"):
        await choose(run_id, 0)


async def test_changed_findings_are_stored_and_the_run_is_announced_again(
    monkeypatch: pytest.MonkeyPatch, database: Database
) -> None:
    monkeypatch.setattr(job_snapshots, "CHUNK_SIZE", 2)
    slot = JobSlot(JobKind.RENAMER, NullEventPublisher(), database=database)
    issues = _issues(5)
    chosen = await finish_run(slot, database, *issues)
    events = RecordingPublisher()
    changed = {
        place: issues[place].model_copy(
            update={"rename_error": f"GET /?X-Plex-Token=hunter2 failed for {place}"}
        )
        for place in (0, 1, 3)
    }

    for run_id in (chosen.run_id, "another-run"):
        await job_snapshots.update_findings(
            slot, run_id, changed, database=database, publisher=events
        )

    assert [row["rename_error"] for row in await run_findings(slot, database)] == [
        "GET /?X-Plex-Token=[REDACTED] failed for 0",
        "GET /?X-Plex-Token=[REDACTED] failed for 1",
        None,
        "GET /?X-Plex-Token=[REDACTED] failed for 3",
        None,
    ]
    [(event, payload)] = events.events
    assert event == "renamer.completed"
    assert (payload["run_id"], payload["results_total"]) == (chosen.run_id, 5)


async def test_a_run_cleared_while_its_findings_change_is_not_announced(
    monkeypatch: pytest.MonkeyPatch, database: Database
) -> None:
    slot = JobSlot(JobKind.RENAMER, NullEventPublisher(), database=database)
    [issue] = _issues(1)
    chosen = await finish_run(slot, database, issue)
    events = RecordingPublisher()
    write_session = database.write_session

    def cleared() -> AbstractAsyncContextManager[AsyncSession]:
        slot.latest = None
        return write_session()

    monkeypatch.setattr(database, "write_session", cleared)
    await job_snapshots.update_findings(
        slot, chosen.run_id, {0: issue}, database=database, publisher=events
    )

    assert events.events == []


@pytest.mark.parametrize("restarted", [False, True])
async def test_clearing_theme_results_survives_a_restart(
    tmp_path: Path, restarted: bool, *, app_config: Settings, database: Database
) -> None:
    probe = JobProbe(JobKind.ASSETS_THEMES, database)
    await probe.run(ManagedJob.planned, 1)
    ended = probe.terminal()
    runtime = make_runtime(
        config_dir=tmp_path,
        events=RecordingPublisher(),
        app_config=app_config,
        database=database,
    )
    if restarted:
        await runtime.jobs.resume()
    else:
        runtime.jobs[JobKind.ASSETS_THEMES].remember(ended)

    await runtime.job_snapshots().clear(ended.run_id)

    assert JobKind.ASSETS_THEMES not in await job_results.latest_runs(database)


async def test_the_log_of_a_running_job_reads_up_to_its_last_line(
    tmp_path: Path, *, app_config: Settings, database: Database
) -> None:
    runtime = make_runtime(
        config_dir=tmp_path, app_config=app_config, database=database
    )
    slot = runtime.jobs[JobKind.SYNC]
    logged, release = asyncio.Event(), asyncio.Event()

    async def body(job: ManagedJob) -> None:
        for title in ("Alien", "Heat"):
            await job.report(JobOutcome.ADDED, title, "new")
        logged.set()
        await release.wait()

    assert slot.start(body)
    await logged.wait()
    assert slot.job is not None
    page = await runtime.job_snapshots().log_page(
        slot.job.run_id, 0, 10, outcomes=frozenset()
    )
    release.set()
    await slot.wait_idle()

    assert [entry.target for entry in page.items] == ["Alien", "Heat"]
