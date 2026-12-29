"""How long the paths that scale with a library take, and how much they hold.

Run by hand, never in CI; "Measuring speed and size" in
``docs/overture/developer/contributing.md`` says how to save and compare runs. Every
workload is one the capacity budgets in ``tests/test_release/test_capacity.py``
hold, at a larger library.
``OVERTURE_BENCHMARK_SCALE`` multiplies every size, such as ``0.1`` for a quick
look.

A scenario's database engine belongs to the event loop it was opened on, so
its setup, every round and its close run on one ``asyncio.Runner``.
"""

lazy import asyncio
lazy import gzip
lazy import json
lazy import os
lazy import subprocess
lazy import sys
lazy import tracemalloc
lazy from collections.abc import Awaitable, Callable
lazy from pathlib import Path
lazy from typing import Any, Protocol

lazy from overture.config import Settings
lazy from scripts.contracts import BUILD_ENVIRONMENT
lazy from tests.helpers import scenarios

#: How many times each workload is timed, after one run to warm it up.
ROUNDS = 3


def _size(count: int) -> int:
    return max(1, round(count * float(os.environ.get("OVERTURE_BENCHMARK_SCALE", "1"))))


class Benchmark(Protocol):
    """What this uses of pytest-benchmark's untyped ``benchmark`` fixture."""

    extra_info: dict[str, object]

    def pedantic[T](
        self,
        target: Callable[..., T],
        *,
        setup: Callable[[], tuple[tuple[Any, ...], dict[str, Any]]] | None = None,
        rounds: int,
        warmup_rounds: int,
        iterations: int,
    ) -> T: ...


def _peak_megabytes(runner: asyncio.Runner, run: Callable[[], Awaitable[Any]]) -> float:
    """The most memory one more run holds; measured apart, as tracing slows it."""
    tracemalloc.start()
    try:
        runner.run(run())
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    return round(peak / 1_048_576, 1)


def _time[T](
    benchmark: Benchmark,
    runner: asyncio.Runner,
    scenario: scenarios.Scenario[T],
) -> T:
    result: T = benchmark.pedantic(
        lambda: runner.run(scenario.run()),
        rounds=ROUNDS,
        warmup_rounds=1,
        iterations=1,
    )
    benchmark.extra_info["peak_mb"] = _peak_megabytes(runner, scenario.run)
    return result


def _database_megabytes(path: Path) -> float:
    files = [path, path.with_name(f"{path.name}-wal")]
    return round(sum(f.stat().st_size for f in files if f.exists()) / 1_048_576, 2)


def test_first_library_sync(
    benchmark: Benchmark, tmp_path: Path, app_config: Settings
) -> None:
    count = _size(5_000)
    rounds = iter(range(ROUNDS + 2))
    paths: list[Path] = []

    with asyncio.Runner() as runner:
        opened: list[scenarios.Scenario[Any]] = []

        def fresh() -> tuple[tuple[scenarios.Scenario[Any]], dict[str, Any]]:
            # A first sync needs an empty library each round.
            path = tmp_path / f"sync-{next(rounds)}.db"
            paths.append(path)
            scenario = runner.run(scenarios.library_sync(path, app_config, count))
            opened.append(scenario)
            return (scenario,), {}

        def sync(scenario: scenarios.Scenario[Any]) -> object:
            return runner.run(scenario.run())

        try:
            benchmark.pedantic(
                sync,
                setup=fresh,
                rounds=ROUNDS,
                warmup_rounds=1,
                iterations=1,
            )
            (last,), _ = fresh()
            benchmark.extra_info["peak_mb"] = _peak_megabytes(runner, last.run)
            benchmark.extra_info["database_mb"] = _database_megabytes(paths[-1])
        finally:
            for scenario in opened:
                runner.run(scenario.close())
    benchmark.extra_info["titles"] = count


def test_resync_of_an_unchanged_library(
    benchmark: Benchmark, tmp_path: Path, app_config: Settings
) -> None:
    count = _size(5_000)
    with asyncio.Runner() as runner:
        scenario = runner.run(
            scenarios.library_sync(tmp_path / "sync.db", app_config, count, synced=True)
        )
        try:
            _time(benchmark, runner, scenario)
        finally:
            runner.run(scenario.close())
    benchmark.extra_info["titles"] = count


def test_library_listing(benchmark: Benchmark, tmp_path: Path) -> None:
    count = _size(10_000)
    with asyncio.Runner() as runner:
        scenario = runner.run(scenarios.library_listing(tmp_path / "list.db", count))
        try:
            summaries = _time(benchmark, runner, scenario)
        finally:
            runner.run(scenario.close())
    body = json.dumps(
        {"items": [s.model_dump(mode="json") for s in summaries], "total": count}
    ).encode()
    benchmark.extra_info |= {
        "titles": count,
        "response_kb": round(len(body) / 1024),
        "gzipped_kb": round(len(gzip.compress(body)) / 1024),
    }


def test_rule_resolution(benchmark: Benchmark, tmp_path: Path) -> None:
    count = _size(5_000)
    with asyncio.Runner() as runner:
        scenario = runner.run(scenarios.rule_resolution(tmp_path / "rules.db", count))
        try:
            _time(benchmark, runner, scenario)
        finally:
            runner.run(scenario.close())
    benchmark.extra_info["titles"] = count


def test_catalog_import(
    benchmark: Benchmark,
    tmp_path: Path,
) -> None:
    count = _size(10_000)
    with asyncio.Runner() as runner:
        scenario = runner.run(scenarios.catalog_import(tmp_path, count))
        try:
            _time(benchmark, runner, scenario)
        finally:
            runner.run(scenario.close())
    benchmark.extra_info |= {
        "entries": count,
        "database_mb": _database_megabytes(tmp_path / "catalog.db"),
    }


def test_realtime_snapshot(benchmark: Benchmark) -> None:
    count = _size(5_000)
    with asyncio.Runner() as runner:
        scenario, socket = runner.run(scenarios.realtime_snapshot(count))
        try:
            _time(benchmark, runner, scenario)
        finally:
            runner.run(scenario.close())
    benchmark.extra_info |= {
        "jobs": count,
        "message_kb": round(len(socket.message.encode()) / 1024),
    }


def test_startup(benchmark: Benchmark) -> None:
    """A fresh process importing Overture and building its app, as a start does."""
    environment = {**os.environ, **BUILD_ENVIRONMENT}
    command = [
        sys.executable,
        "-c",
        (
            "from overture.config import Settings;"
            " from overture.main import create_app;"
            " from overture.runtime import RuntimeServices;"
            " create_app(RuntimeServices(Settings()))"
        ),
    ]
    benchmark.pedantic(
        lambda: subprocess.run(command, env=environment, check=True),  # ruff: ignore[subprocess-without-shell-equals-true] -- this interpreter, fixed arguments
        rounds=ROUNDS,
        warmup_rounds=1,
        iterations=1,
    )
