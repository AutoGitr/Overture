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
lazy from overture.integrations.tmdb import TMDBClient
lazy from overture.jobs.lifecycle import ManagedJobLifecycle
lazy from overture.jobs.slot import JobContext, ManagedBackgroundJob
lazy from overture.media_servers.registry import ProviderRegistry
lazy from overture.runtime import build_runtime
lazy from overture.schemas.settings import ConnectivityStatusResponse
lazy from overture.version import APP_VERSION
lazy from tests.helpers.media_servers import configure
lazy from tests.helpers.publishers import NullEventPublisher
lazy from tests.helpers.runtime_helpers import make_runtime
lazy from tests.helpers.waits import HANG_GUARD


def _record_shutdown(
    runtime: runtime_module.RuntimeServices,
    monkeypatch: pytest.MonkeyPatch,
    events: list[str],
) -> None:
    """Probe real collaborators without weakening their construction contracts."""

    async def stop_background_jobs() -> None:
        events.append("background_jobs.stop")

    monkeypatch.setattr(runtime.background_jobs, "stop", stop_background_jobs)
    for name in ("provider_registry", "proxy_clients", "tmdb"):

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

    async def fake_status(
        _provider_registry: ProviderRegistry,
        _tmdb_client: TMDBClient,
    ) -> ConnectivityStatusResponse:
        events.append("status.map")
        connectivity_done.set()
        return ConnectivityStatusResponse(media_server=True, tmdb=True)

    def always_accessible(*_args: object) -> bool:
        return True

    monkeypatch.setattr(runtime_module.os, "access", always_accessible)
    monkeypatch.setattr(runtime.database, "initialize", fake_init_db)
    runtime.connectivity_probe = fake_status
    _record_shutdown(runtime, monkeypatch, events)
    for field, label in (
        ("download_runner", "download"),
        ("sync", "sync"),
        ("backups", "backup"),
        ("assets", "assets"),
        ("catalog", "catalog"),
    ):

        async def start(name: str = label) -> None:
            events.append(f"{name}.start")

        def stop(name: str = label) -> None:
            events.append(f"{name}.stop")

        monkeypatch.setattr(getattr(runtime, field), "start", start)
        monkeypatch.setattr(getattr(runtime, field), "stop", stop)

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
    runtime = build_runtime(
        app_settings=app_config, database=database, config_dir=tmp_path / "config"
    )
    _stub_startup(runtime, monkeypatch, events, connectivity_done)

    with caplog.at_level(logging.INFO, logger="overture.runtime"):
        await runtime.start()
    # The formatted startup line names the user the server runs as.
    assert re.search(
        rf"^Overture {re.escape(APP_VERSION)} starting \(Python .+, "
        r"UID=\d+ GID=\d+, timezone ",
        caplog.messages[0],
    )
    assert events[:6] == [
        "db.init",
        "download.start",
        "sync.start",
        "backup.start",
        "assets.start",
        "catalog.start",
    ]
    await asyncio.wait_for(connectivity_done.wait(), timeout=HANG_GUARD)
    assert "status.map" in events

    await runtime.stop()

    assert events[-11:] == [
        "background_jobs.stop",
        "catalog.stop",
        "assets.stop",
        "backup.stop",
        "sync.stop",
        "download.stop",
        "provider_registry.close",
        "proxy_clients.close",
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
    runtime = build_runtime(
        app_settings=app_config, database=database, config_dir=tmp_path / "config"
    )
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
    runtime = build_runtime(
        app_settings=app_config, database=database, config_dir=tmp_path / "config"
    )
    _stub_startup(runtime, monkeypatch, [], asyncio.Event())
    sent: list[str] = []

    async def broadcast(event: str, _payload: object) -> None:
        sent.append(event)

    monkeypatch.setattr(runtime.events, "broadcast", broadcast)
    await runtime.start()
    health = runtime.provider_registry.providers()[0].health
    health.record(MediaServerState.UNREACHABLE, "unreachable")
    await asyncio.sleep(0)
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
    runtime = build_runtime(
        app_settings=app_config, database=database, config_dir=tmp_path / "config"
    )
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


async def test_runtime_rejects_a_config_path_that_is_not_a_directory(
    tmp_path: Path,
    *,
    app_config: Settings,
    database: Database,
) -> None:
    config_path = tmp_path / "config"
    config_path.write_text("not a directory")

    runtime = make_runtime(
        config_dir=config_path, app_config=app_config, database=database
    )
    with pytest.raises(
        RuntimeError, match="Could not create persistent config directory"
    ):
        await runtime.start()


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

    runtime = build_runtime(
        app_settings=app_config, database=database, config_dir=tmp_path / "config"
    )
    monkeypatch.setattr(database, "initialize", fail_init_db)
    _record_shutdown(runtime, monkeypatch, events)

    with pytest.raises(RuntimeError, match="database unavailable"):
        await runtime.start()
    await runtime.stop()

    assert events == [
        "background_jobs.stop",
        "provider_registry.close",
        "proxy_clients.close",
        "tmdb.close",
        "image_workers.shutdown",
        "engine.dispose",
    ]


def test_build_runtime_shares_one_instance_of_each_dependency(
    *, app_config: Settings, database: Database
) -> None:
    """Every runtime-owned service must reuse the container's own singletons.

    Guards against the factory quietly constructing a second copy of a shared
    service (an extra job registry, a second asset store), which would split
    state between collaborators that are meant to observe the same thing.
    """
    runtime = build_runtime(database=database, app_settings=app_config)

    # This test is about how build_runtime wires the concrete services, so it
    registry = runtime.provider_registry
    art_matcher = runtime.art_matcher
    sync = runtime.sync
    backups = runtime.backups
    assets = runtime.assets

    assert sync.reconciler.publisher is runtime.events
    assert sync.reconciler.asset_storage is runtime.asset_storage

    art_handler = runtime.download_runner.art_handler
    theme_handler = runtime.download_runner.theme_handler
    assert art_handler.provider_registry is registry
    assert art_handler.asset_storage is runtime.asset_storage
    assert art_handler.image_workers is runtime.image_workers
    assert theme_handler.asset_storage is runtime.asset_storage
    assert theme_handler.youtube_resolver is runtime.youtube

    assert art_matcher.provider_registry is runtime.provider_registry
    assert art_matcher.image_workers is runtime.image_workers
    assert sync.provider_registry is runtime.provider_registry
    assert sync.downloads is runtime.downloads
    assert backups.scheduler is runtime.scheduler
    assert sync.schedules.scheduler is runtime.scheduler
    assert assets.schedules.scheduler is runtime.scheduler
    assert assets.downloads is runtime.downloads
    assert assets.art_matcher is runtime.art_matcher
    assert assets.youtube_resolver is runtime.youtube
    # One registry, not two: the schedule service and the WebSocket resync
    # layer must observe the same background jobs.
    assert assets.background_jobs is runtime.background_jobs


def test_build_runtime_uses_the_supplied_database_hooks(
    *, app_config: Settings, database: Database
) -> None:
    """The factory's only injection points are the database hooks."""
    runtime = build_runtime(database=database, app_settings=app_config)

    assert runtime.database is database
    assert runtime.database.engine is database.engine
    assert runtime.app_settings is app_config


async def test_startup_restores_each_jobs_last_run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    app_config: Settings,
    database: Database,
) -> None:
    before = ManagedBackgroundJob(
        ManagedJobLifecycle(JobKind.SYNC), NullEventPublisher(), database=database
    )
    running = asyncio.Event()

    async def body(context: JobContext) -> None:
        await context.publish_lifecycle(
            LifecycleStatus.STARTED, {"done": 0, "total": 2}
        )
        running.set()
        await asyncio.Event().wait()

    assert before.start_with_context(body)
    await running.wait()
    await before.shutdown()
    runtime = build_runtime(
        app_settings=app_config, database=database, config_dir=tmp_path / "config"
    )
    _stub_startup(runtime, monkeypatch, [], asyncio.Event())

    await runtime.start()
    await runtime.stop()

    restored = runtime.job_slots[JobKind.SYNC].final_snapshot
    assert restored is not None
    assert restored.event == "sync.stopped"


async def test_startup_names_each_service_that_answers(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    *,
    app_config: Settings,
    database: Database,
) -> None:
    app_config.TMDB_READ_ACCESS_TOKEN = SecretStr("token")
    runtime = build_runtime(
        app_settings=app_config, database=database, config_dir=tmp_path / "config"
    )
    done = asyncio.Event()
    _stub_startup(runtime, monkeypatch, [], done)

    with caplog.at_level(logging.INFO, logger="overture.runtime"):
        await runtime.start()
        await asyncio.wait_for(done.wait(), timeout=HANG_GUARD)
        await asyncio.sleep(0)
    await runtime.stop()

    assert "Connected to TMDB" in caplog.messages


async def test_an_announcement_that_fails_is_logged_and_a_late_one_is_dropped(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    *,
    app_config: Settings,
    database: Database,
) -> None:
    runtime = build_runtime(
        app_settings=app_config, database=database, config_dir=tmp_path / "config"
    )
    _stub_startup(runtime, monkeypatch, [], asyncio.Event())
    sending = asyncio.Event()

    async def broadcast(_event: str, payload: dict[str, object]) -> None:
        if payload["state"] == "unreachable":
            raise OSError("no socket")
        sending.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(runtime.events, "broadcast", broadcast)
    await runtime.start()
    health = runtime.provider_registry.providers()[0].health
    health.record(MediaServerState.UNREACHABLE, "unreachable")
    health.record(MediaServerState.REACHABLE)
    await asyncio.wait_for(sending.wait(), timeout=HANG_GUARD)
    await asyncio.wait_for(runtime.stop(), timeout=HANG_GUARD)

    assert "Runtime task failed" in caplog.text
    assert "Overture stopped, but" not in caplog.text


async def test_a_shutdown_whose_steps_fail_runs_the_rest_and_names_them(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    *,
    app_config: Settings,
    database: Database,
) -> None:
    events: list[str] = []
    runtime = build_runtime(
        app_settings=app_config, database=database, config_dir=tmp_path / "config"
    )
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


async def test_runtime_rejects_a_config_folder_it_cannot_write(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    app_config: Settings,
    database: Database,
) -> None:
    def read_only(*_args: object) -> bool:
        return False

    monkeypatch.setattr(runtime_module.os, "access", read_only)
    runtime = make_runtime(
        config_dir=tmp_path, app_config=app_config, database=database
    )

    with pytest.raises(RuntimeError, match="is not writable"):
        await runtime.start()
