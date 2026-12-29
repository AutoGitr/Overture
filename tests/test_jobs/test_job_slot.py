"""One run at a time, one terminal event for each, and a slot that always frees.

The browser leaves its "running" view only when a terminal event arrives, so
however a run ends, the slot publishes exactly one.
"""

lazy import asyncio
lazy import contextlib
lazy import logging
lazy from collections.abc import AsyncGenerator
lazy from contextlib import asynccontextmanager
lazy from typing import Any
lazy from unittest.mock import AsyncMock

lazy import pytest
lazy from sqlmodel import select
lazy from sqlmodel.ext.asyncio.session import AsyncSession

lazy from overture.db.models.job_result import JobRun
lazy from overture.db.session import Database
lazy from overture.domain import JobKind, JobOutcome, LifecycleStatus
lazy from overture.jobs import results as job_results
lazy from overture.jobs.lifecycle import INTERRUPTED_MESSAGE
lazy from overture.jobs.runner import ManagedJob
lazy from overture.jobs.slot import JobSlot
lazy from overture.schemas.jobs import JobEvent
lazy from overture.utils.errors import ConflictError, OvertureError
lazy from overture.utils.failures import UNEXPECTED_FAILURE
lazy from overture.utils.waiting import someone_waits, waited_on
lazy from tests.helpers.publishers import NullEventPublisher
lazy from tests.helpers.runtime_helpers import (
    JobProbe,
    finish_run,
)
lazy from tests.helpers.waits import HANG_GUARD


async def _forever(_job: ManagedJob) -> None:
    await asyncio.Event().wait()


async def _nothing(_job: ManagedJob) -> None:
    return None


@pytest.mark.parametrize("kind", JobKind)
@pytest.mark.parametrize("shutdown", [False, True])
async def test_every_kind_recovers_one_durable_terminal_summary(
    kind: JobKind, *, shutdown: bool, database: Database
) -> None:
    slot = JobSlot(kind, NullEventPublisher(), database=database)
    running = asyncio.Event()

    async def body(job: ManagedJob) -> None:
        job.done = 3
        await job.planned(9)
        await job.write_log()
        running.set()
        await asyncio.Event().wait()

    assert slot.start(body)
    await running.wait()
    if shutdown:
        await slot.shutdown()
    else:
        # Startup reconciles an unfinished journal; no coroutine is replayed.
        await job_results.interrupt_unfinished(database)
    latest = (await job_results.latest_runs(database))[kind]
    assert latest.finished_at is not None
    ended = JobEvent.model_validate(latest.summary)
    assert (ended.kind, ended.status) == (kind, LifecycleStatus.STOPPED)
    assert ended.error == INTERRUPTED_MESSAGE
    if shutdown:
        assert (latest.summary["done"], latest.summary["total"]) == (3, 9)
    async with database.read_session() as session:
        assert len((await session.exec(select(JobRun))).all()) == 1
    await slot.shutdown()


async def test_a_run_publishes_its_start_and_its_end(database: Database) -> None:
    probe = JobProbe(JobKind.SYNC, database)

    await probe.run(_nothing)

    assert probe.names() == ["sync.started", "sync.completed"]
    assert probe.terminal().error is None
    assert probe.slot.running is False


async def test_stopping_a_run_keeps_what_it_counted(database: Database) -> None:
    probe = JobProbe(JobKind.SYNC, database)
    running = asyncio.Event()

    async def body(job: ManagedJob) -> None:
        await job.planned(4)
        await job.report(JobOutcome.ADDED, "Alien", "new")
        running.set()
        await asyncio.Event().wait()

    assert probe.slot.start(body)
    assert probe.slot.start(body) is None
    await running.wait()

    assert probe.slot.stop() is True
    async with asyncio.timeout(HANG_GUARD):
        await probe.slot.wait_idle()

    assert probe.names()[-1] == "sync.stopped"
    ended = probe.terminal()
    assert (ended.done, ended.total, ended.error) == (1, 4, None)
    assert ended.finished_at is not None
    assert probe.slot.stop() is False


async def test_stopping_twice_lets_a_run_undo_what_the_first_stop_has_it_undo(
    database: Database,
) -> None:
    probe = JobProbe(JobKind.SYNC, database)
    running, undoing, undone = asyncio.Event(), asyncio.Event(), asyncio.Event()
    cleaned: list[bool] = []

    async def body(_job: ManagedJob) -> None:
        running.set()
        try:
            await asyncio.Event().wait()
        finally:
            undoing.set()
            await undone.wait()
            cleaned.append(True)

    assert probe.slot.start(body)
    await running.wait()
    assert probe.slot.stop() is True
    await undoing.wait()

    assert probe.slot.stop() is True
    await asyncio.sleep(0)
    undone.set()
    await probe.slot.wait_idle()

    assert cleaned == [True]
    assert probe.names() == ["sync.started", "sync.stopped"]


async def test_a_run_stopped_before_it_began_leaves_no_trace(
    database: Database,
) -> None:
    probe = JobProbe(JobKind.SYNC, database)

    assert probe.slot.start(_forever)
    assert probe.slot.stop() is True
    await probe.slot.wait_idle()

    assert probe.slot.running is False
    assert probe.names() == []


async def test_a_stop_during_the_terminal_write_changes_nothing(
    monkeypatch: pytest.MonkeyPatch, database: Database
) -> None:
    probe = JobProbe(JobKind.SYNC, database)
    ending, release = asyncio.Event(), asyncio.Event()
    persist = job_results.persist

    async def held(*args: Any, **kwargs: Any) -> None:
        if probe.names():
            ending.set()
            await release.wait()
        await persist(*args, **kwargs)

    monkeypatch.setattr(job_results, "persist", held)
    assert probe.slot.start(_nothing)
    await ending.wait()
    assert probe.slot.stop() is True
    await asyncio.sleep(0)
    release.set()
    await probe.slot.wait_idle()

    assert probe.names() == ["sync.started", "sync.completed"]
    assert probe.terminal().status is LifecycleStatus.COMPLETED


@pytest.mark.parametrize(
    ("failure", "message", "traced_at"),
    [
        (OvertureError("work blew up"), "work blew up", logging.DEBUG),
        (OSError("disk gone"), "disk gone", logging.DEBUG),
        (KeyError("bug"), UNEXPECTED_FAILURE, logging.ERROR),
    ],
    ids=["refusal", "system", "defect"],
)
async def test_a_failed_run_ends_on_one_failed_event_and_its_logged_error(
    failure: Exception,
    message: str,
    traced_at: int,
    caplog: pytest.LogCaptureFixture,
    database: Database,
) -> None:
    caplog.set_level(logging.DEBUG, logger="overture.jobs")
    probe = JobProbe(JobKind.ASSETS_ART, database)

    async def body(_job: ManagedJob) -> None:
        raise failure

    with contextlib.suppress(KeyError):
        await probe.run(body)

    assert probe.names() == ["assets_art.started", "assets_art.failed"]
    ended = probe.terminal()
    assert ended.error == message
    assert ended.log_targets == {JobOutcome.ERROR: 1}
    assert ended.log is not None
    assert ended.log.format() == f"Error Assets art run - {message}"
    [record] = [record for record in caplog.records if record.exc_info]
    assert record.levelno == traced_at
    assert record.exc_info
    assert record.exc_info[1] is failure


async def test_a_slot_frees_when_the_end_of_its_run_cannot_be_published(
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
    database: Database,
) -> None:
    probe = JobProbe(JobKind.SYNC, database)
    monkeypatch.setattr(
        ManagedJob, "publish", AsyncMock(side_effect=OSError("disk full"))
    )

    await probe.run(_nothing)

    assert "Could not publish the library sync failed event" in caplog.text
    assert probe.slot.running is False
    assert probe.slot.latest is None


async def test_a_stopping_slot_starts_no_run(database: Database) -> None:
    slot = JobSlot(JobKind.SYNC, NullEventPublisher(), database=database)

    assert slot.stop() is False
    await slot.shutdown()
    with pytest.raises(ConflictError, match="is stopping"):
        slot.start(_nothing)


async def test_a_run_a_request_starts_is_background_work(database: Database) -> None:
    waited: list[bool] = []

    async def body(_job: ManagedJob) -> None:
        waited.append(someone_waits())

    with waited_on():
        await JobProbe(JobKind.ASSETS_ART, database).run(body)

    assert waited == [False]


async def test_a_running_job_shows_its_latest_event_and_no_result(
    database: Database,
) -> None:
    probe = JobProbe(JobKind.ASSETS_ART, database)
    seen: list[tuple[LifecycleStatus, bool]] = []

    async def body(job: ManagedJob) -> None:
        await job.report(JobOutcome.QUEUED, "A", "working", finished=False)
        assert probe.slot.latest is not None
        seen.append((probe.slot.latest.status, probe.slot.final is None))

    await probe.run(body)

    assert seen == [(LifecycleStatus.PROGRESS, True)]
    assert probe.terminal().status is LifecycleStatus.COMPLETED


async def test_a_result_is_cleared_only_as_its_own_run(
    database: Database,
) -> None:
    probe = JobProbe(JobKind.RENAMER, database)
    earlier = await finish_run(probe.slot, database)
    shown = await finish_run(probe.slot, database)

    assert not await probe.slot.clear(earlier.run_id)
    assert await probe.slot.clear(shown.run_id)
    assert not await probe.slot.clear(shown.run_id)

    assert probe.events == [("job.snapshot.cleared", {"kind": JobKind.RENAMER})]
    assert await job_results.latest_runs(database) == {}


async def test_a_result_replaced_while_it_is_cleared_stays(
    monkeypatch: pytest.MonkeyPatch, database: Database
) -> None:
    probe = JobProbe(JobKind.RENAMER, database)
    shown = await finish_run(probe.slot, database)
    write_session = database.write_session

    @asynccontextmanager
    async def replaced() -> AsyncGenerator[AsyncSession]:
        async with write_session() as session:
            yield session
        await finish_run(probe.slot, database)

    monkeypatch.setattr(database, "write_session", replaced)
    first = probe.slot.latest

    monkeypatch.setattr(job_results, "persist", AsyncMock())
    assert not await probe.slot.clear(shown.run_id)
    assert probe.slot.latest is not first
    assert probe.names() == []
