"""Execution and lifecycle regressions for the application scheduler."""

lazy import asyncio
lazy from collections.abc import Callable, Coroutine
lazy from contextlib import nullcontext
lazy from dataclasses import dataclass
lazy from datetime import UTC, datetime, timedelta
lazy from typing import Any

lazy import pytest

lazy from overture.config import Settings
lazy from overture.services.schedules.scheduler import SchedulerService
lazy from tests.helpers.waits import HANG_GUARD


@dataclass(slots=True)
class Clock:
    current: datetime

    def now(self, _tz: object) -> datetime:
        return self.current


def setter(event: asyncio.Event) -> Callable[[], Coroutine[Any, Any, None]]:
    async def run() -> None:
        event.set()

    return run


async def noop() -> None:
    return None


def every_minute(
    scheduler: SchedulerService, func: Callable[[], Coroutine[Any, Any, None]]
) -> None:
    scheduler.set_cron_job(
        "job", "Job", enabled=True, func=func, cron_expression="* * * * *"
    )


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    value = Clock(datetime(2026, 3, 29, 0, 30, tzinfo=UTC))
    monkeypatch.setattr("overture.utils.time.datetime", value)
    return value


async def test_registration_wakes_idle_loop_and_dispatches_cron(
    app_config: Settings, clock: Clock
) -> None:
    app_config.TZ = "Europe/Stockholm"
    scheduler = SchedulerService(app_config=app_config)
    called = asyncio.Event()
    scheduler.start()
    await asyncio.sleep(0)
    try:
        scheduler.set_cron_job(
            "job", "Job", enabled=True, func=setter(called), cron_expression="0 4 * * *"
        )
        assert scheduler.next_run("job") == datetime.fromisoformat(
            "2026-03-29T04:00:00+02:00"
        )
        clock.current = datetime(2026, 3, 29, 2, tzinfo=UTC)
        await asyncio.wait_for(called.wait(), timeout=HANG_GUARD)
        assert scheduler.next_run("job") == datetime.fromisoformat(
            "2026-03-30T04:00:00+02:00"
        )
        scheduler.remove_job("job")
        assert scheduler.next_run("job") is None
    finally:
        await scheduler.stop()


@pytest.mark.parametrize("remove_first", [False, True])
async def test_replaced_job_does_not_overlap_active_callback(
    app_config: Settings, clock: Clock, *, remove_first: bool
) -> None:
    scheduler = SchedulerService(app_config=app_config)
    entered, release, replacement = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def callback() -> None:
        entered.set()
        await release.wait()

    every_minute(scheduler, callback)
    clock.current += timedelta(minutes=1)
    scheduler.start()
    try:
        await asyncio.wait_for(entered.wait(), timeout=HANG_GUARD)
        if remove_first:
            scheduler.remove_job("job")
        every_minute(scheduler, setter(replacement))
        clock.current += timedelta(minutes=1)
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        assert not replacement.is_set()
        release.set()
        await asyncio.sleep(0)
        # The last registration wakes the loop for the minute that has passed.
        every_minute(scheduler, setter(replacement))
        clock.current += timedelta(minutes=1)
        await asyncio.wait_for(replacement.wait(), timeout=HANG_GUARD)
    finally:
        await scheduler.stop()


async def test_failed_callback_does_not_block_next_execution(
    app_config: Settings, clock: Clock, caplog: pytest.LogCaptureFixture
) -> None:
    scheduler = SchedulerService(app_config=app_config)
    called = asyncio.Event()

    async def fail() -> None:
        called.set()
        raise RuntimeError("scheduled failure")

    scheduler.start()
    try:
        for failures in (1, 2):
            called.clear()
            every_minute(scheduler, fail)
            clock.current += timedelta(minutes=1)
            await asyncio.wait_for(called.wait(), timeout=HANG_GUARD)
            await asyncio.sleep(0)
            assert caplog.text.count("Scheduled task job failed") == failures
    finally:
        await scheduler.stop()


@pytest.mark.parametrize("cleanup_fails", [False, True])
async def test_stop_cancels_running_callbacks_and_reports_a_failing_one(
    app_config: Settings, clock: Clock, *, cleanup_fails: bool
) -> None:
    scheduler = SchedulerService(app_config=app_config)
    entered, ended = asyncio.Event(), asyncio.Event()

    async def callback() -> None:
        entered.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError as exc:
            ended.set()
            if cleanup_fails:
                raise RuntimeError("callback cleanup failed") from exc
            raise

    every_minute(scheduler, callback)
    clock.current += timedelta(minutes=1)
    scheduler.start()
    await asyncio.wait_for(entered.wait(), timeout=HANG_GUARD)
    with (
        pytest.raises(RuntimeError, match="Scheduled callback failed")
        if cleanup_fails
        else nullcontext()
    ):
        await scheduler.stop()
    assert ended.is_set()
    assert not scheduler.running


def test_invalid_replacement_preserves_registered_job(app_config: Settings) -> None:
    scheduler = SchedulerService(app_config=app_config)
    scheduler.set_cron_job(
        "job", "Job", enabled=True, func=noop, cron_expression="0 3 * * *"
    )
    previous = scheduler.next_run("job")
    with pytest.raises(ValueError, match="valid 5-field crontab"):
        scheduler.set_cron_job(
            "job", "Job", enabled=True, func=noop, cron_expression="0 0 31 2 *"
        )
    assert scheduler.next_run("job") == previous


@pytest.mark.parametrize("cron", ["0 * * * *", "* * * * *"])
@pytest.mark.parametrize("delay_minutes", [5, 6])
async def test_misfire_grace_applies_to_latest_due_occurrence(
    app_config: Settings, clock: Clock, cron: str, delay_minutes: int
) -> None:
    app_config.TZ = "UTC"
    clock.current = datetime(2026, 1, 1, tzinfo=UTC)
    scheduler = SchedulerService(app_config=app_config)
    called = asyncio.Event()
    scheduler.set_cron_job(
        "job", "Job", enabled=True, func=setter(called), cron_expression=cron
    )
    clock.current += timedelta(hours=2, minutes=delay_minutes)
    scheduler.start()
    try:
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        assert called.is_set() == (delay_minutes == 5 or cron == "* * * * *")
    finally:
        await scheduler.stop()


async def test_a_job_runs_when_its_time_comes_without_being_woken(
    app_config: Settings, clock: Clock
) -> None:
    scheduler = SchedulerService(app_config=app_config)
    called = asyncio.Event()
    every_minute(scheduler, setter(called))
    clock.current += timedelta(seconds=59.99)
    scheduler.start()
    try:
        await asyncio.sleep(0)
        assert not called.is_set()
        clock.current += timedelta(seconds=1)
        await asyncio.wait_for(called.wait(), timeout=HANG_GUARD)
    finally:
        await scheduler.stop()


def test_disabling_a_job_removes_it(app_config: Settings) -> None:
    scheduler = SchedulerService(app_config=app_config)

    scheduler.set_cron_job(
        "sync", "Job", enabled=True, func=noop, cron_expression="0 * * * *"
    )
    assert scheduler.next_run("sync") is not None
    scheduler.set_cron_job("sync", "Job", enabled=False, func=noop, cron_expression="")
    assert scheduler.next_run("sync") is None


async def test_a_stopped_scheduler_takes_no_job(app_config: Settings) -> None:
    scheduler = SchedulerService(app_config=app_config)
    scheduler.start()
    # Starting it again leaves the running loop alone.
    scheduler.start()
    assert scheduler.running
    await scheduler.stop()
    await scheduler.stop()

    with pytest.raises(RuntimeError, match="closed"):
        scheduler.start()
    with pytest.raises(RuntimeError, match="closed"):
        every_minute(scheduler, noop)
