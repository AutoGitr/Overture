"""Backup orchestration, persisted schedules and failure events."""

lazy import asyncio
lazy import sqlite3
lazy from contextlib import closing
lazy from datetime import timedelta
lazy from pathlib import Path
lazy from typing import Any
lazy from unittest.mock import AsyncMock

lazy import pytest
lazy from fastapi import FastAPI
lazy from sqlalchemy.exc import SQLAlchemyError

lazy from overture.config import Settings
lazy from overture.db.session import Database
lazy from overture.domain import JobKind, LifecycleStatus
lazy from overture.jobs import results as job_results
lazy from overture.jobs.registry import Jobs
lazy from overture.runtime import RuntimeServices
lazy from overture.schemas.backup import (
    BackupCreatedResponse,
    BackupRetention,
    BackupScheduleUpdate,
)
lazy from overture.schemas.jobs import JobEvent
lazy from overture.services.backup import service as backup_module
lazy from overture.services.backup.files import (
    BackupStore,
)
lazy from overture.services.backup.service import BackupService
lazy from overture.services.storage.image_cache import ImageCache
lazy from overture.utils.errors import ConflictError, OvertureError
lazy from overture.utils.time import utc_now
lazy from tests.helpers.runtime_helpers import (
    RecordingPublisher,
    make_image_cache,
)
lazy from tests.helpers.schedules import ManualScheduler
lazy from tests.helpers.waits import HANG_GUARD


def _store(tmp_path: Path) -> BackupStore:
    return BackupStore(tmp_path / "overture.db", tmp_path / "backups")


@pytest.mark.parametrize("retention_fails", [False, True])
async def test_scheduled_backup_is_independent_of_retention(
    retention_fails: bool,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    app_config: Settings,
    database: Database,
) -> None:
    publisher = RecordingPublisher()
    scheduler = ManualScheduler(app_config=app_config)
    service = BackupService(
        scheduler=scheduler,
        jobs=Jobs(publisher, database=database),
        store=_store(tmp_path),
        image_cache=make_image_cache(app_config),
        app_config=app_config,
        database=database,
    )
    operations: list[str] = []

    async def create(*, retention: BackupRetention) -> BackupCreatedResponse:
        assert retention == BackupRetention()
        assert publisher.names() == ["backup.started"]
        operations.append("backup")
        return BackupCreatedResponse(filename="backup.db")

    async def retention(**_: object) -> None:
        assert operations == ["backup"]
        assert publisher.names() == ["backup.started"]
        operations.append("retention")
        if retention_fails:
            raise SQLAlchemyError("retention failed")

    monkeypatch.setattr(service.store, "create", create)
    monkeypatch.setattr(backup_module, "run_retention_pass", retention)
    await service.update_schedule(BackupScheduleUpdate(enabled=True))
    await scheduler.run("auto_backup")
    await service.jobs[JobKind.BACKUP].wait_idle()
    terminal = "backup.completed"
    assert operations == ["backup"]
    assert publisher.names() == ["backup.started", terminal]
    ended = service.jobs[JobKind.BACKUP].final
    assert ended is not None
    assert ended.status is LifecycleStatus.COMPLETED
    payload = publisher.payloads(terminal)[0]
    assert payload["schedule"] == "Automatic backups"


@pytest.fixture
def image_cache(app_config: Settings) -> ImageCache:
    return make_image_cache(app_config)


@pytest.fixture
def publisher() -> RecordingPublisher:
    return RecordingPublisher()


@pytest.fixture
def scheduler(app_config: Settings) -> ManualScheduler:
    return ManualScheduler(app_config=app_config)


@pytest.fixture
def backup_service(
    tmp_path: Path,
    scheduler: ManualScheduler,
    publisher: RecordingPublisher,
    app_config: Settings,
    database: Database,
    image_cache: ImageCache,
) -> BackupService:
    return BackupService(
        scheduler=scheduler,
        jobs=Jobs(publisher, database=database),
        store=_store(tmp_path),
        image_cache=image_cache,
        app_config=app_config,
        database=database,
    )


async def test_manual_backup_success_announces_and_lists_the_saved_file(
    backup_service: BackupService,
    publisher: RecordingPublisher,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    create = AsyncMock(
        return_value=BackupCreatedResponse(filename="overture_20260101_030000.db")
    )
    monkeypatch.setattr(backup_service.store, "create", create)
    backup_service.store.directory.mkdir()
    (backup_service.store.directory / "overture_20260101_030000.db").write_bytes(
        b"backup"
    )

    response = await backup_service.backup_now()

    assert response.filename == "overture_20260101_030000.db"
    create.assert_awaited_once_with(retention=BackupRetention())
    assert publisher.names() == ["backup.started", "backup.completed"]
    completed = publisher.payloads("backup.completed")[0]
    assert completed["schedule"] is None
    assert (
        completed["started_at"] == publisher.payloads("backup.started")[0]["started_at"]
    )
    assert completed["finished_at"] is not None
    listed = await backup_service.list_backups()
    assert [entry.filename for entry in listed.backups] == [response.filename]
    assert listed.directory == str(backup_service.store.directory)


@pytest.mark.parametrize("cancel", [False, True])
async def test_inflight_backup_snapshot_and_durable_terminal_state(
    backup_service: BackupService,
    database: Database,
    test_app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
    *,
    cancel: bool,
) -> None:
    entered, release = asyncio.Event(), asyncio.Event()

    async def create(**_kwargs: Any) -> BackupCreatedResponse:
        entered.set()
        await release.wait()
        return BackupCreatedResponse(filename="backup.db")

    monkeypatch.setattr(backup_service.store, "create", create)
    runtime: RuntimeServices = test_app.state.runtime
    runtime.jobs = backup_service.jobs
    builder = runtime.realtime_snapshot()
    task = asyncio.create_task(backup_service.backup_now())
    stopping: asyncio.Task[None] | None = None
    try:
        await asyncio.wait_for(entered.wait(), timeout=HANG_GUARD)
        [snapshot] = (await builder.capture("epoch", 1)).jobs
        assert snapshot.status is LifecycleStatus.STARTED
        with pytest.raises(ConflictError):
            await backup_service.backup_now()
        stopping = asyncio.create_task(backup_service.stop())
        await asyncio.sleep(0)
        assert not stopping.done()
        if cancel:
            assert backup_service.jobs[JobKind.BACKUP].stop()
        else:
            release.set()
        await asyncio.gather(task, return_exceptions=True)
        await stopping
        latest = (await job_results.latest_runs(database))[JobKind.BACKUP]
        assert latest.finished_at is not None
        [snapshot] = (await builder.capture("epoch", 1)).jobs
        assert snapshot == JobEvent.model_validate(latest.summary)
        assert snapshot.status == ("stopped" if cancel else "completed")
        if cancel:
            with pytest.raises(OvertureError, match="The backup was stopped"):
                await task
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)
        if stopping is not None:
            await stopping


@pytest.mark.parametrize("scheduled", [False, True])
@pytest.mark.parametrize(
    "failure",
    [OvertureError("disk unavailable"), SQLAlchemyError("database unavailable")],
)
async def test_backup_failure_is_announced_and_manual_calls_raise(
    backup_service: BackupService,
    scheduler: ManualScheduler,
    publisher: RecordingPublisher,
    monkeypatch: pytest.MonkeyPatch,
    scheduled: bool,
    failure: Exception,
) -> None:
    monkeypatch.setattr(backup_service.store, "create", AsyncMock(side_effect=failure))
    await backup_service.update_schedule(BackupScheduleUpdate(enabled=True))
    if scheduled:
        await scheduler.run("auto_backup")
        await backup_service.jobs[JobKind.BACKUP].wait_idle()
    else:
        with pytest.raises(OvertureError, match=str(failure)):
            await backup_service.backup_now()
    assert publisher.names() == ["backup.started", "backup.failed"]
    event = publisher.payloads("backup.failed")[0]
    assert (event["schedule"] is not None) is scheduled
    assert event["error"] == str(failure)
    ended = backup_service.jobs[JobKind.BACKUP].final
    assert ended is not None
    assert ended.status is LifecycleStatus.FAILED


async def test_a_scheduled_backup_is_skipped_while_one_runs(
    backup_service: BackupService,
    scheduler: ManualScheduler,
    publisher: RecordingPublisher,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level("INFO")
    release = asyncio.Event()
    await backup_service.update_schedule(BackupScheduleUpdate(enabled=True))
    assert backup_service.jobs[JobKind.BACKUP].start(lambda _job: release.wait())

    await scheduler.run("auto_backup")
    release.set()
    await backup_service.jobs[JobKind.BACKUP].wait_idle()

    assert "Skipped a scheduled backup" in caplog.text
    assert publisher.names() == ["backup.started", "backup.completed"]


async def test_pre_upgrade_backup_never_applies_retention(
    backup_service: BackupService, monkeypatch: pytest.MonkeyPatch
) -> None:
    create = AsyncMock(return_value=BackupCreatedResponse(filename="before-upgrade.db"))
    monkeypatch.setattr(backup_service.store, "create", create)
    await backup_service.backup_before_upgrade("abc123")
    create.assert_awaited_once_with(retention=None, revision="abc123")
    assert backup_service.jobs[JobKind.BACKUP].final is None


async def test_start_restores_schedule_and_registers_independent_retention(
    backup_service: BackupService,
    scheduler: ManualScheduler,
    image_cache: ImageCache,
    monkeypatch: pytest.MonkeyPatch,
    database: Database,
) -> None:
    retention = BackupRetention(latest=3, daily=2, weekly=1, monthly=0)
    await backup_service.update_schedule(
        BackupScheduleUpdate(
            enabled=True, cron_expression="0 4 * * *", retention=retention
        )
    )
    scheduler.remove_job("auto_backup")
    prune = AsyncMock()
    close = AsyncMock()
    monkeypatch.setattr(backup_module, "run_retention_pass", prune)
    monkeypatch.setattr(backup_service.store, "close", close)

    await backup_service.start()
    saved = await backup_service.get_schedule()
    assert saved.enabled is True
    assert saved.cron_expression == "0 4 * * *"
    assert saved.retention == retention
    assert saved.next_run is not None
    # Every instance reaches it within a day, however often it restarts.
    cleaned = scheduler.next_run("retention")
    assert cleaned is not None
    assert cleaned <= utc_now() + timedelta(days=1)
    await scheduler.run("retention")
    prune.assert_awaited_once_with(database=database, image_cache=image_cache)

    disabled = await backup_service.update_schedule(BackupScheduleUpdate(enabled=False))
    assert disabled.enabled is False
    assert disabled.next_run is None
    assert disabled.retention == retention
    await backup_service.stop()
    close.assert_awaited_once_with()


async def test_backup_update_schedule_validates_and_applies_saved_values(
    backup_service: BackupService,
) -> None:
    store = backup_service.store
    store.directory.mkdir()
    for index in range(7):
        (store.directory / f"overture_20000101_00000{index}.db").write_bytes(b"x")

    updated = await backup_service.update_schedule(
        BackupScheduleUpdate(
            enabled=True,
            cron_expression="0 3 * * *",
            retention=BackupRetention(latest=5, monthly=0),
        ),
    )

    # A saved retention applies at once, not only from the next backup.
    assert len(list(store.directory.iterdir())) == 5

    assert updated.enabled is True
    assert updated.retention == BackupRetention(latest=5, monthly=0)
    assert updated.next_run is not None
    assert await backup_service.get_schedule() == updated


async def test_retrying_an_upgrade_replaces_the_backup_of_its_revision(
    tmp_path: Path,
) -> None:
    store = _store(tmp_path)
    with closing(sqlite3.connect(store.database_path)) as database:
        database.execute("CREATE TABLE auth_sessions (id INTEGER)")
    store.directory.mkdir()
    scheduled = store.directory / "overture_20261120_030000_024105.db"
    scheduled.write_bytes(b"x")
    other = store.directory / "overture_20261119_090000_1_at_b9e2f4a7c613.db"
    other.write_bytes(b"x")

    first = await store.create(retention=None, revision="d7b3e9a1c524")
    second = await store.create(retention=None, revision="d7b3e9a1c524")

    assert first.filename.endswith("_at_d7b3e9a1c524.db")
    assert second.removed == [first.filename]
    assert sorted(path.name for path in store.directory.iterdir()) == sorted(
        [scheduled.name, other.name, second.filename]
    )
    newest, *_ = await store.list_backups()
    assert newest.filename == second.filename
