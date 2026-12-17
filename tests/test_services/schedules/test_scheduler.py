"""Execution and lifecycle regressions for the application scheduler."""

lazy import asyncio
lazy from collections.abc import Callable, Coroutine
lazy from dataclasses import dataclass
lazy from datetime import UTC, datetime, timedelta
lazy from typing import Any

lazy import pytest

lazy from overture.config import Settings
lazy from overture.services.schedules.scheduler import (
    ScheduledJobInfo,
    SchedulerService,
)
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


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    value = Clock(datetime(2026, 3, 29, 0, 30, tzinfo=UTC))
    monkeypatch.setattr("overture.utils.time.datetime", value)
    return value


async def test_interval_dispatch_coalesces_and_preserves_phase(
    app_config: Settings, clock: Clock
) -> None:
    app_config.TZ = "Europe/Stockholm"
    scheduler = SchedulerService(app_config=app_config)
    called = asyncio.Event()
    scheduler.set_interval_job("job", enabled=True, func=setter(called), minutes=60)
    info = scheduler.job_info("job")
    assert info.next_run == datetime.fromisoformat("2026-03-29T03:30:00+02:00")
    clock.current += timedelta(hours=3, seconds=20)
    scheduler.start()
    try:
        await asyncio.wait_for(called.wait(), timeout=HANG_GUARD)
        assert scheduler.job_info("job").next_run == datetime.fromisoformat(
            "2026-03-29T06:30:00+02:00"
        )
        called.clear()
        await asyncio.sleep(0)
        assert not called.is_set()
    finally:
        await scheduler.stop()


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
            "job", enabled=True, func=setter(called), cron_expression="0 4 * * *"
        )
        assert scheduler.job_info("job").next_run == datetime.fromisoformat(
            "2026-03-29T04:00:00+02:00"
        )
        clock.current = datetime(2026, 3, 29, 2, tzinfo=UTC)
        await asyncio.wait_for(called.wait(), timeout=HANG_GUARD)
        assert scheduler.job_info("job").next_run == datetime.fromisoformat(
            "2026-03-30T04:00:00+02:00"
        )
        scheduler.remove_job("job")
        assert not scheduler.job_info("job").enabled
    finally:
        await scheduler.stop()


@pytest.mark.parametrize("remove_first", [False, True])
async def test_replaced_job_does_not_overlap_active_callback(
    app_config: Settings, clock: Clock, *, remove_first: bool
) -> None:
    scheduler = SchedulerService(app_config=app_config)
    entered = asyncio.Event()
    replacement = asyncio.Event()

    async def callback() -> None:
        entered.set()
        await asyncio.Event().wait()

    scheduler.set_interval_job("job", enabled=True, func=callback, minutes=1)
    active = scheduler.trigger_job("job")
    assert scheduler.trigger_job("job") is active
    await asyncio.wait_for(entered.wait(), timeout=HANG_GUARD)
    if remove_first:
        scheduler.remove_job("job")
    scheduler.set_interval_job("job", enabled=True, func=setter(replacement), minutes=1)
    clock.current += timedelta(minutes=1)
    scheduler.start()
    try:
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        assert not replacement.is_set()
        assert scheduler.trigger_job("job") is active
        active.cancel()
        with pytest.raises(asyncio.CancelledError):
            await active
        await scheduler.trigger_job("job")
        assert replacement.is_set()
    finally:
        await scheduler.stop()


async def test_stop_cancels_callbacks_before_they_enter(app_config: Settings) -> None:
    scheduler = SchedulerService(app_config=app_config)
    entered = asyncio.Event()
    scheduler.set_interval_job("job", enabled=True, func=setter(entered), minutes=1)
    pending = scheduler.trigger_job("job")
    await scheduler.stop()
    assert pending.cancelled()
    assert not entered.is_set()
    await scheduler.stop()


async def test_failed_callback_does_not_block_next_execution(
    app_config: Settings, caplog: pytest.LogCaptureFixture
) -> None:
    scheduler = SchedulerService(app_config=app_config)

    async def fail() -> None:
        raise RuntimeError("scheduled failure")

    scheduler.set_interval_job("job", enabled=True, func=fail, minutes=1)
    try:
        for _ in range(2):
            with pytest.raises(RuntimeError, match="scheduled failure"):
                await scheduler.trigger_job("job")
        assert "Scheduled task job failed" in caplog.text
    finally:
        await scheduler.stop()


def test_invalid_replacement_preserves_registered_job(app_config: Settings) -> None:
    scheduler = SchedulerService(app_config=app_config)
    scheduler.set_cron_job("job", enabled=True, func=noop, cron_expression="0 3 * * *")
    previous = scheduler.job_info("job", include_trigger=True)
    with pytest.raises(ValueError, match="valid 5-field crontab"):
        scheduler.set_cron_job(
            "job", enabled=True, func=noop, cron_expression="0 0 31 2 *"
        )
    assert scheduler.job_info("job", include_trigger=True) == previous


@pytest.mark.parametrize("cron", [None, "0 * * * *", "* * * * *"])
@pytest.mark.parametrize("delay_minutes", [5, 6])
async def test_misfire_grace_applies_to_latest_due_occurrence(
    app_config: Settings, clock: Clock, cron: str | None, delay_minutes: int
) -> None:
    app_config.TZ = "UTC"
    clock.current = datetime(2026, 1, 1, tzinfo=UTC)
    scheduler = SchedulerService(app_config=app_config)
    called = asyncio.Event()
    if cron is None:
        scheduler.set_interval_job("job", enabled=True, func=setter(called), minutes=60)
    else:
        scheduler.set_cron_job(
            "job", enabled=True, func=setter(called), cron_expression=cron
        )
    clock.current += timedelta(hours=2, minutes=delay_minutes)
    scheduler.start()
    try:
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        assert called.is_set() == (delay_minutes == 5 or cron == "* * * * *")
    finally:
        await scheduler.stop()


async def test_scheduler_stop_drains_owned_callback(*, app_config: Settings) -> None:
    scheduler = SchedulerService(app_config=app_config)
    entered = asyncio.Event()

    async def callback() -> None:
        entered.set()
        await asyncio.Event().wait()

    scheduler.set_interval_job("owned", enabled=True, func=callback, minutes=1)
    scheduler.start()
    task = scheduler.trigger_job("owned")
    await entered.wait()
    await scheduler.stop()
    assert task.cancelled()
    assert not scheduler.running
    with pytest.raises(RuntimeError, match="closed"):
        scheduler.set_interval_job("late", enabled=True, func=callback, minutes=1)
    await scheduler.stop()


async def test_scheduler_reports_failed_callback_cleanup(
    *, app_config: Settings
) -> None:
    scheduler = SchedulerService(app_config=app_config)
    entered = asyncio.Event()

    async def callback() -> None:
        entered.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError as exc:
            raise RuntimeError("callback cleanup failed") from exc

    scheduler.set_interval_job("failed", enabled=True, func=callback, minutes=1)
    scheduler.start()
    task = scheduler.trigger_job("failed")
    await entered.wait()
    with pytest.raises(RuntimeError, match="Scheduled callback failed"):
        await scheduler.stop()
    assert task.done()
    assert not scheduler.running


def test_scheduler_service_replaces_removes_and_reports_jobs(
    *, app_config: Settings
) -> None:
    scheduler = SchedulerService(app_config=app_config)

    assert scheduler.set_cron_job(
        "sync",
        enabled=True,
        func=noop,
        cron_expression="0 * * * *",
    )
    info = scheduler.job_info("sync")
    assert info.enabled is True
    assert info.next_run is not None

    assert not scheduler.set_cron_job(
        "sync",
        enabled=False,
        func=noop,
        cron_expression="",
    )
    assert scheduler.job_info("sync") == ScheduledJobInfo(
        enabled=False,
        next_run=None,
    )


async def test_a_stopped_scheduler_takes_no_job(app_config: Settings) -> None:
    scheduler = SchedulerService(app_config=app_config)
    scheduler.start()
    # Starting it again leaves the running loop alone.
    scheduler.start()
    assert scheduler.running
    with pytest.raises(KeyError, match="not found"):
        scheduler.trigger_job("unknown")
    await scheduler.stop()

    with pytest.raises(RuntimeError, match="closed"):
        scheduler.start()
    with pytest.raises(RuntimeError, match="closed"):
        scheduler.trigger_job("unknown")
    with pytest.raises(RuntimeError, match="closed"):
        scheduler.set_cron_job(
            "job", enabled=True, func=noop, cron_expression="0 * * * *"
        )


def test_an_interval_job_needs_an_interval_until_it_is_disabled(
    app_config: Settings,
) -> None:
    scheduler = SchedulerService(app_config=app_config)

    with pytest.raises(ValueError, match="must be positive"):
        scheduler.set_interval_job("job", enabled=True, func=noop, minutes=0)
    scheduler.set_interval_job("job", enabled=True, func=noop, minutes=5)
    assert not scheduler.set_interval_job("job", enabled=False, func=noop, minutes=0)
    assert not scheduler.job_info("job").enabled


async def test_a_job_runs_when_its_time_comes_without_being_woken(
    app_config: Settings, clock: Clock
) -> None:
    scheduler = SchedulerService(app_config=app_config)
    called = asyncio.Event()
    scheduler.set_interval_job("job", enabled=True, func=setter(called), minutes=1)
    clock.current += timedelta(seconds=59.99)
    scheduler.start()
    try:
        await asyncio.sleep(0)
        assert not called.is_set()
        clock.current += timedelta(seconds=1)
        await asyncio.wait_for(called.wait(), timeout=HANG_GUARD)
    finally:
        await scheduler.stop()


async def test_a_job_triggered_as_its_last_run_ends_runs_again(
    app_config: Settings,
) -> None:
    scheduler = SchedulerService(app_config=app_config)
    runs: list[asyncio.Task[None]] = []
    release = asyncio.Event()

    async def count() -> None:
        if len(runs) > 1:
            await release.wait()

    scheduler.set_interval_job("job", enabled=True, func=count, minutes=1)
    runs.append(scheduler.trigger_job("job"))
    # Runs after the job's only step, before the scheduler hears it ended.
    asyncio.get_running_loop().call_soon(
        lambda: runs.append(scheduler.trigger_job("job"))
    )
    await runs[0]
    await asyncio.sleep(0)

    assert runs[1] is not runs[0]
    # The first run's end leaves the second one tracked.
    assert scheduler.trigger_job("job") is runs[1]
    release.set()
    await runs[1]
