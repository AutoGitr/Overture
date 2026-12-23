"""Stopping a run: exactly one terminal event, and a slot that always frees.

Five features share one job slot, and the browser leaves its "running" view
only when a terminal event arrives. Both halves of that promise are tested
here rather than through each runner: the body publishes its own terminal
event when it cooperates, and the slot publishes one when it does not.
"""

lazy import asyncio
lazy from collections.abc import Callable
lazy from typing import Any, override
lazy from unittest.mock import AsyncMock

lazy import pytest
lazy from sqlmodel import select

lazy from overture.db.models.job_result import JobRun
lazy from overture.db.session import Database
lazy from overture.domain import JobKind, LifecycleStatus
lazy from overture.jobs import results as job_results
lazy from overture.jobs import slot as slot_module
lazy from overture.jobs.lifecycle import INTERRUPTED_MESSAGE
lazy from overture.jobs.runner import JobContext, run_managed_job
lazy from overture.jobs.slot import ManagedBackgroundJob
lazy from overture.jobs.tally import JobTally
lazy from overture.utils.errors import ConflictError
lazy from overture.ws.events import validate_event_payload
lazy from tests.helpers.runtime_helpers import RecordingPublisher
lazy from tests.helpers.waits import HANG_GUARD


@pytest.mark.parametrize(
    "kind", [kind for kind in JobKind if kind is not JobKind.DOWNLOAD]
)
@pytest.mark.parametrize("shutdown", [False, True])
async def test_all_operation_kinds_recover_one_durable_terminal_summary(
    kind: JobKind, *, shutdown: bool, database: Database
) -> None:
    publisher = RecordingPublisher()
    slot = ManagedBackgroundJob(kind, publisher, database=database)
    running = asyncio.Event()
    details = {"done": 3, "total": 9}

    async def body(context: JobContext) -> None:
        await context.publish_lifecycle(LifecycleStatus.STARTED, details)
        await context.publish_lifecycle(LifecycleStatus.PROGRESS, details)
        running.set()
        await asyncio.Event().wait()

    assert slot.start_with_context(body)
    await running.wait()
    if shutdown:
        await slot.shutdown()
    else:
        # Startup reconciles an unfinished journal; no coroutine is replayed.
        await job_results.interrupt_unfinished(database)
    latest = (await job_results.latest_runs(database))[kind]
    assert latest.finished_at is not None
    assert latest.event == f"{kind.event_prefix}.stopped"
    validate_event_payload(latest.event, latest.summary)
    payload = latest.summary
    assert payload["job"]["status"] == "stopped"
    assert payload["job"]["error"] == {"message": INTERRUPTED_MESSAGE}
    assert (payload["done"], payload["total"]) == (3, 9)
    async with database.read_session() as session:
        assert len((await session.exec(select(JobRun))).all()) == 1
    await slot.shutdown()


def _slot(publisher: RecordingPublisher, database: Database) -> ManagedBackgroundJob:
    return ManagedBackgroundJob(JobKind.SYNC, publisher, database=database)


def _terminal(publisher: RecordingPublisher, event: str) -> dict[str, Any]:
    """Return the single payload published for one terminal event name."""
    payloads = publisher.payloads(event)
    assert len(payloads) == 1, publisher.names()
    return payloads[0]


async def test_a_cooperative_body_publishes_one_stopped_event(
    database: Database,
) -> None:
    running = asyncio.Event()
    publisher = RecordingPublisher()
    slot = _slot(publisher, database)

    async def body(context: JobContext) -> None:
        async with run_managed_job(context, JobTally()) as job:
            await job.started()
            running.set()
            await context.stop_event.wait()

    assert slot.start_with_context(body)
    task = slot.task
    assert task is not None
    await running.wait()

    assert slot.request_stop() is True
    await slot.wait_idle()

    assert publisher.names() == ["sync.started", "sync.stopped"]
    assert slot.running is False


async def test_a_body_that_ignores_the_stop_flag_is_cancelled_and_still_reports(
    monkeypatch: pytest.MonkeyPatch,
    database: Database,
) -> None:
    """A run parked in a call that never returns must not keep the slot.

    The flag alone cannot end that run, and without the terminal event the
    view stays on "running" with a timer counting up forever.
    """
    running = asyncio.Event()
    publisher = RecordingPublisher()
    monkeypatch.setattr(slot_module, "STOP_GRACE_SECONDS", 0.01)
    slot = _slot(publisher, database)

    async def body(context: JobContext) -> None:
        async with run_managed_job(context, JobTally()) as job:
            await job.started()
            await job.planned(4)
            job.tally.done = 1
            await job.progress()
            running.set()
            await asyncio.Event().wait()

    assert slot.start_with_context(body)
    task = slot.task
    assert task is not None
    await running.wait()

    assert slot.request_stop() is True
    async with asyncio.timeout(1):
        await slot.wait_idle()

    assert slot.running is False
    assert task.cancelled() is True
    payload = _terminal(publisher, "sync.stopped")
    assert payload["job"]["status"] == "stopped"
    # The counters the user was watching survive the cancellation.
    assert payload["done"] == 1
    assert payload["total"] == 4
    assert payload["finished_at"]


async def test_a_body_that_raises_past_its_guard_reports_failed_once(
    database: Database,
) -> None:
    publisher = RecordingPublisher()
    slot = _slot(publisher, database)

    async def body(_context: JobContext) -> None:
        raise TypeError("bad wiring")

    assert slot.start_with_context(body)
    task = slot.task
    assert task is not None
    await slot.wait_idle()

    assert publisher.names() == ["sync.failed"]
    assert _terminal(publisher, "sync.failed")["job"]["error"]["message"]
    assert slot.running is False


async def test_asking_twice_to_stop_cancels_an_unresponsive_run_once(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    database: Database,
) -> None:
    running = asyncio.Event()
    monkeypatch.setattr(slot_module, "STOP_GRACE_SECONDS", 0.01)
    slot = _slot(RecordingPublisher(), database)

    async def body(_context: JobContext) -> None:
        running.set()
        await asyncio.Event().wait()

    assert slot.start_with_context(body)
    await running.wait()

    assert slot.request_stop() is True
    assert slot.request_stop() is True
    async with asyncio.timeout(HANG_GUARD):
        await slot.wait_idle()

    assert caplog.text.count("did not stop within") == 1


async def test_a_run_that_ended_on_its_own_is_not_reported_twice(
    database: Database,
) -> None:
    """The slot publishes only for a run that never reached a terminal event."""
    publisher = RecordingPublisher()
    slot = _slot(publisher, database)

    async def body(context: JobContext) -> None:
        async with run_managed_job(context, JobTally()) as job:
            await job.started()

    assert slot.start_with_context(body)
    task = slot.task
    assert task is not None
    await slot.wait_idle()

    assert publisher.names() == ["sync.started", "sync.completed"]


def test_stopping_an_idle_slot_reports_that_nothing_was_running(
    database: Database,
) -> None:
    slot = _slot(RecordingPublisher(), database)

    assert slot.request_stop() is False


async def test_shutdown_returns_once_a_cancelled_run_has_reported(
    database: Database,
) -> None:
    """Shutdown waits for the run's teardown without spinning on finished work."""
    publisher = RecordingPublisher()
    slot = _slot(publisher, database)

    async def forever(_context: JobContext) -> None:
        await asyncio.Event().wait()

    assert slot.start_with_context(forever)

    async with asyncio.timeout(5):
        await slot.shutdown()

    assert slot.running is False
    assert publisher.names() == ["sync.stopped"]


class SlowPublisher(RecordingPublisher):
    @override
    async def broadcast(
        self,
        event: str,
        payload: Any = None,
        *,
        before_publish: Callable[[], None] | None = None,
    ) -> None:
        for _ in range(5):
            await asyncio.sleep(0)
        await super().broadcast(event, payload, before_publish=before_publish)


async def test_a_body_that_ends_in_time_is_not_cancelled_as_well(
    caplog: pytest.LogCaptureFixture,
    database: Database,
) -> None:
    """The slot is still publishing the run's end when its watchdog looks."""
    slot = _slot(SlowPublisher(), database)

    async def body(context: JobContext) -> None:
        await context.stop_event.wait()
        raise TypeError("stopped halfway")

    slot.start_with_context(body)
    assert slot.request_stop() is True
    async with asyncio.timeout(HANG_GUARD):
        await slot.wait_idle()

    assert "did not stop within" not in caplog.text
    assert slot.running is False


async def test_a_slot_frees_when_the_end_of_its_run_cannot_be_published(
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
    database: Database,
) -> None:
    slot = _slot(RecordingPublisher(), database)
    monkeypatch.setattr(
        JobContext,
        "publish_lifecycle",
        AsyncMock(side_effect=OSError("disk full")),
    )

    async def body(_context: JobContext) -> None:
        raise TypeError("bad wiring")

    slot.start_with_context(body)
    async with asyncio.timeout(HANG_GUARD):
        await slot.wait_idle()

    assert "Could not publish the" in caplog.text


async def test_a_body_that_fails_after_its_result_keeps_the_result(
    caplog: pytest.LogCaptureFixture,
    database: Database,
) -> None:
    publisher = RecordingPublisher()
    slot = _slot(publisher, database)

    async def body(context: JobContext) -> None:
        async with run_managed_job(context, JobTally()) as job:
            await job.started()
        raise TypeError("too late")

    slot.start_with_context(body)
    await slot.wait_idle()

    assert publisher.names() == ["sync.started", "sync.completed"]
    assert "failed after publishing its result" in caplog.text


async def test_a_stopping_slot_starts_no_run(
    database: Database,
) -> None:
    slot = _slot(RecordingPublisher(), database)

    await slot.shutdown()
    with pytest.raises(ConflictError, match="is stopping"):
        slot.start_with_context(unused_body)


async def unused_body(_context: JobContext) -> None:
    raise AssertionError("A stopping slot runs nothing")
