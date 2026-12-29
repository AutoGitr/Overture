"""Application runtime startup/shutdown sequencing."""

lazy import asyncio
lazy import logging
lazy import re
lazy from pathlib import Path

lazy import pytest
lazy from pydantic import SecretStr
lazy from sqlalchemy.ext.asyncio import AsyncEngine

lazy from overture import runtime as runtime_module
lazy from overture.config import Settings
lazy from overture.db.session import Database
lazy from overture.domain import JobKind, LifecycleStatus, MediaServerState, ServerType
lazy from overture.jobs.slot import JobSlot, ManagedJob
lazy from overture.runtime import RuntimeServices
lazy from overture.schemas.settings import ConnectivityStatusResponse
lazy from overture.services.settings import SettingsService
lazy from overture.version import APP_VERSION
lazy from tests.helpers.media_servers import configure
lazy from tests.helpers.publishers import NullEventPublisher
lazy from tests.helpers.waits import HANG_GUARD


def _record_shutdown(
    runtime: runtime_module.RuntimeServices,
    monkeypatch: pytest.MonkeyPatch,
    events: list[str],
) -> None:
    """Probe real collaborators without weakening their construction contracts."""

    async def stop_background_jobs() -> None:
        events.append("background_jobs.stop")

    monkeypatch.setattr(runtime.jobs, "stop", stop_background_jobs)
    for name in ("provider_registry", "images", "tmdb"):

        async def close(label: str = name) -> None:
            events.append(f"{label}.close")

        monkeypatch.setattr(getattr(runtime, name), "close", close)
    monkeypatch.setattr(
        runtime.image_workers,
        "shutdown",
        lambda: events.append("image_workers.shutdown"),
    )

    engine_type = type(runtime.database.engine)
    real_dispose = engine_type.dispose

    async def dispose(engine: AsyncEngine, close: bool = True) -> None:
        events.append("engine.dispose")
        await real_dispose(engine, close)

    monkeypatch.setattr(engine_type, "dispose", dispose)


def _stub_startup(
    runtime: runtime_module.RuntimeServices,
    monkeypatch: pytest.MonkeyPatch,
    events: list[str],
    connectivity_done: asyncio.Event,
) -> None:
    """Record startup and shutdown in *events*, with no database or loops run."""

    async def fake_init_db(_before_upgrade: object) -> None:
        events.append("db.init")

    async def fake_status(_service: SettingsService) -> ConnectivityStatusResponse:
        events.append("status.map")
        connectivity_done.set()
        return ConnectivityStatusResponse(media_server=True, tmdb=True)

    monkeypatch.setattr(runtime.database, "initialize", fake_init_db)
    monkeypatch.setattr(SettingsService, "connectivity", fake_status)
    _record_shutdown(runtime, monkeypatch, events)
    for field, label in (
        ("download_runner", "download"),
        ("schedules", "schedules"),
        ("backups", "backup"),
        ("catalog", "catalog"),
    ):
        service = getattr(runtime, field)

        async def start(name: str = label) -> None:
            events.append(f"{name}.start")

        def stop(name: str = label) -> None:
            events.append(f"{name}.stop")

        monkeypatch.setattr(service, "start", start)
        if hasattr(service, "stop"):
            monkeypatch.setattr(service, "stop", stop)

    async def ping() -> None:
        events.append("ping.start")
        await asyncio.Event().wait()

    monkeypatch.setattr(runtime.websockets, "start_ping_loop", ping)


async def test_runtime_starts_and_stops_managers_in_order(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    *,
    app_config: Settings,
    database: Database,
) -> None:
    events: list[str] = []
    connectivity_done = asyncio.Event()
    runtime = RuntimeServices(app_config, database=database, config_dir=tmp_path)
    _stub_startup(runtime, monkeypatch, events, connectivity_done)

    with caplog.at_level(logging.INFO, logger="overture.runtime"):
        await runtime.start()
    # The formatted startup line names the user the server runs as.
    assert re.search(
        rf"^Overture {re.escape(APP_VERSION)} starting \(Python .+, "
        r"UID=\d+ GID=\d+, timezone ",
        caplog.messages[0],
    )
    assert events[:5] == [
        "db.init",
        "download.start",
        "backup.start",
        "schedules.start",
        "catalog.start",
    ]
    await asyncio.wait_for(connectivity_done.wait(), timeout=HANG_GUARD)
    assert "status.map" in events

    await runtime.stop()

    assert events[-9:] == [
        "schedules.stop",
        "backup.stop",
        "background_jobs.stop",
        "download.stop",
        "provider_registry.close",
        "images.close",
        "tmdb.close",
        "image_workers.shutdown",
        "engine.dispose",
    ]


async def test_startup_warns_of_a_server_folder_that_is_not_mounted(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    *,
    app_config: Settings,
    database: Database,
) -> None:
    collections = tmp_path / "collections"
    collections.mkdir()
    server = configure(
        app_config,
        type=ServerType.JELLYFIN,
        path_map=f"/data/media={tmp_path / 'missing'}",
        collections_path=collections,
    )
    runtime = RuntimeServices(app_config, database=database, config_dir=tmp_path)
    _stub_startup(runtime, monkeypatch, [], asyncio.Event())

    with caplog.at_level(logging.WARNING, logger="overture.runtime"):
        await runtime.start()
    await runtime.stop()

    missing = (
        f"{server.variable('path_map')} names {tmp_path / 'missing'}, "
        "which is not a folder here; check the mount"
    )
    assert [m for m in caplog.messages if "check the mount" in m] == [missing]


async def test_no_media_server_is_announced_once_shutdown_begins(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    app_config: Settings,
    database: Database,
) -> None:
    runtime = RuntimeServices(app_config, database=database, config_dir=tmp_path)
    _stub_startup(runtime, monkeypatch, [], asyncio.Event())
    sent: list[str] = []

    def publish(event: str, _payload: object) -> None:
        sent.append(event)

    monkeypatch.setattr(runtime.events, "publish", publish)
    await runtime.start()
    health = runtime.provider_registry.providers()[0].health
    health.record(MediaServerState.UNREACHABLE, "unreachable")
    assert sent == ["media-server.status"]

    stopping = asyncio.create_task(runtime.stop())
    await asyncio.sleep(0)
    health.record(MediaServerState.REACHABLE)
    await stopping

    assert sent == ["media-server.status"]


async def test_an_overrunning_shutdown_names_the_step_still_running(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    *,
    app_config: Settings,
    database: Database,
) -> None:
    runtime = RuntimeServices(app_config, database=database, config_dir=tmp_path)
    released = asyncio.Event()

    async def hang() -> None:
        await released.wait()

    monkeypatch.setattr(runtime.tmdb, "close", hang)
    monkeypatch.setattr(runtime_module, "SHUTDOWN_TIMEOUT", 0.05)

    with (
        caplog.at_level(logging.ERROR, logger="overture.runtime"),
        pytest.raises(TimeoutError),
    ):
        await runtime.stop()

    assert "still stopping: tmdb client" in caplog.text
    released.set()
    await runtime.stop()


async def test_runtime_disposes_engine_when_database_initialization_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    app_config: Settings,
    database: Database,
) -> None:
    events: list[str] = []

    async def fail_init_db(_before_upgrade: object) -> None:
        raise RuntimeError("database unavailable")

    runtime = RuntimeServices(app_config, database=database, config_dir=tmp_path)
    monkeypatch.setattr(database, "initialize", fail_init_db)
    _record_shutdown(runtime, monkeypatch, events)

    with pytest.raises(RuntimeError, match="database unavailable"):
        await runtime.start()
    await runtime.stop()

    assert events == [
        "provider_registry.close",
        "images.close",
        "tmdb.close",
        "image_workers.shutdown",
        "engine.dispose",
    ]


async def test_startup_restores_each_jobs_last_run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    app_config: Settings,
    database: Database,
) -> None:
    before = JobSlot(JobKind.SYNC, NullEventPublisher(), database=database)
    running = asyncio.Event()

    async def body(job: ManagedJob) -> None:
        await job.planned(2)
        running.set()
        await asyncio.Event().wait()

    assert before.start(body)
    await running.wait()
    await before.shutdown()
    runtime = RuntimeServices(app_config, database=database, config_dir=tmp_path)
    _stub_startup(runtime, monkeypatch, [], asyncio.Event())

    await runtime.start()
    await runtime.stop()

    restored = runtime.jobs[JobKind.SYNC].final
    assert restored is not None
    assert restored.status is LifecycleStatus.STOPPED


async def test_startup_names_each_service_that_answers(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    *,
    app_config: Settings,
    database: Database,
) -> None:
    app_config.TMDB_READ_ACCESS_TOKEN = SecretStr("token")
    runtime = RuntimeServices(app_config, database=database, config_dir=tmp_path)
    done = asyncio.Event()
    _stub_startup(runtime, monkeypatch, [], done)

    with caplog.at_level(logging.INFO, logger="overture.runtime"):
        await runtime.start()
        await asyncio.wait_for(done.wait(), timeout=HANG_GUARD)
        await asyncio.sleep(0)
    await runtime.stop()

    assert "Connected to TMDB" in caplog.messages


async def test_a_shutdown_whose_steps_fail_runs_the_rest_and_names_them(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    *,
    app_config: Settings,
    database: Database,
) -> None:
    events: list[str] = []
    runtime = RuntimeServices(app_config, database=database, config_dir=tmp_path)
    _stub_startup(runtime, monkeypatch, events, asyncio.Event())

    async def ping() -> None:
        try:
            await asyncio.Event().wait()
        finally:
            raise OSError("socket closed")

    def fail() -> None:
        raise OSError("library is busy")

    monkeypatch.setattr(runtime.websockets, "start_ping_loop", ping)
    monkeypatch.setattr(runtime.library, "close", fail)
    await runtime.start()
    await asyncio.sleep(0)

    with pytest.raises(RuntimeError, match="Application teardown failed"):
        await runtime.stop()

    assert "failed to stop: websocket ping, library" in caplog.text
    assert events[-1] == "engine.dispose"
