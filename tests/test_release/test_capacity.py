"""Capacity budgets for the paths that scale with a user's library.

Each workload comes from ``tests/helpers/scenarios.py``, which the benchmarks in
``tests/benchmarks`` time too; these hold the line, those measure a change.
"""

lazy import asyncio
lazy import json
lazy import os
lazy import time
lazy import tracemalloc
lazy from collections.abc import Awaitable, Callable
lazy from pathlib import Path
lazy from typing import Any

lazy import pytest
lazy from fastapi.middleware.gzip import GZipMiddleware
lazy from fastapi.responses import JSONResponse
lazy from sqlalchemy.ext.asyncio import AsyncEngine
lazy from sqlmodel import SQLModel, func, select
lazy from sqlmodel.ext.asyncio.session import AsyncSession
lazy from starlette.applications import Starlette
lazy from starlette.routing import Route
lazy from starlette.testclient import TestClient

lazy from overture.config import Settings
lazy from overture.db.models.catalog import CatalogItem, CatalogItemSeason
lazy from overture.db.models.media_item import MediaItem
lazy from overture.domain import JobOutcome
lazy from tests.helpers import scenarios
lazy from tests.helpers.workload import watching_the_event_loop

pytestmark = pytest.mark.serial


def _count(name: str, default: int) -> int:
    value = int(os.environ.get(name, default))
    if value < 1:
        raise ValueError(f"{name} must be positive")
    return value


async def _stored(engine: AsyncEngine | None, model: type[SQLModel]) -> int:
    assert engine is not None
    async with AsyncSession(engine) as session:
        return (await session.exec(select(func.count()).select_from(model))).one()


async def _measured[T](run: Callable[[], Awaitable[T]]) -> tuple[T, float, int]:
    """What *run* returns, the seconds it took and the most memory it held."""
    tracemalloc.start()
    started = time.perf_counter()
    try:
        result = await run()
        elapsed = time.perf_counter() - started
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    return result, elapsed, peak


async def test_first_sync_stays_within_time_and_memory_budgets(
    tmp_path: Path, *, app_config: Settings
) -> None:
    item_count = _count("OVERTURE_SYNC_CAPACITY_ITEMS", 1_000)
    time_budget = float(os.environ.get("OVERTURE_SYNC_BUDGET_SECONDS", "40"))
    memory_budget = 192 * 1024 * 1024
    scenario = await scenarios.library_sync(
        tmp_path / "sync.db", app_config, item_count
    )
    try:
        report, elapsed, peak = await _measured(scenario.run)
        assert report[JobOutcome.ADDED] == item_count
        assert report[JobOutcome.ERROR] == 0
        assert await _stored(scenario.engine, MediaItem) == item_count
        assert elapsed <= time_budget, (elapsed, time_budget, item_count)
        assert peak <= memory_budget, (peak, memory_budget, item_count)
    finally:
        await scenario.close()


async def test_catalog_import_stays_bounded_and_deduplicates_dns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, app_config: Settings
) -> None:
    entry_count = _count("OVERTURE_CATALOG_CAPACITY_ITEMS", 3_000)
    time_budget = float(os.environ.get("OVERTURE_CATALOG_BUDGET_SECONDS", "20"))
    memory_budget = 256 * 1024 * 1024
    scenario, resolved = await scenarios.catalog_import(
        tmp_path, app_config, monkeypatch, entry_count
    )
    try:
        _, elapsed, peak = await _measured(scenario.run)
        assert 1 <= len(resolved) <= (entry_count + 99) // 100
        assert await _stored(scenario.engine, CatalogItem) == entry_count
        assert await _stored(scenario.engine, CatalogItemSeason) == entry_count // 2
        assert elapsed <= time_budget, (elapsed, time_budget, entry_count)
        assert peak <= memory_budget, (peak, memory_budget, entry_count)
    finally:
        await scenario.close()


async def test_large_realtime_snapshot_has_a_serialization_budget() -> None:
    snapshot_count = _count("OVERTURE_SNAPSHOT_CAPACITY_JOBS", 2_000)
    scenario, socket = await scenarios.realtime_snapshot(snapshot_count)
    try:
        _, elapsed, peak = await _measured(scenario.run)
    finally:
        await asyncio.sleep(0)
        await scenario.close()
    envelope = json.loads(socket.message)
    assert envelope["event"] == "realtime.snapshot"
    assert len(envelope["data"]["downloads"]) == snapshot_count
    assert elapsed <= 2
    assert peak <= 64 * 1024 * 1024
    assert len(socket.message.encode()) <= 2 * 1024 * 1024


async def test_resolving_a_rule_stays_within_time_memory_and_stall_budgets(
    tmp_path: Path,
) -> None:
    item_count = _count("OVERTURE_SYNC_CAPACITY_ITEMS", 1_000)
    time_budget = float(os.environ.get("OVERTURE_RULE_BUDGET_SECONDS", "2"))
    stall_budget = float(os.environ.get("OVERTURE_RULE_STALL_SECONDS", "0.5"))
    memory_budget = 64 * 1024 * 1024
    scenario = await scenarios.rule_resolution(tmp_path / "rules.db", item_count)
    try:
        started = time.perf_counter()
        async with watching_the_event_loop() as stall:
            matched = await scenario.run()
        elapsed = time.perf_counter() - started
        _, _, peak = await _measured(scenario.run)

        assert matched
        assert elapsed <= time_budget, (elapsed, time_budget, item_count)
        assert stall.longest <= stall_budget, (stall.longest, item_count)
        assert peak <= memory_budget, (peak, memory_budget, item_count)
    finally:
        await scenario.close()


async def test_library_listing_chunks_large_libraries_and_gzips(
    tmp_path: Path,
) -> None:
    """Listing > CHUNK_SIZE items with catalog/seasons stays fast and gzipped."""
    item_count = _count("OVERTURE_LIST_CAPACITY_ITEMS", 1_200)
    time_budget = float(os.environ.get("OVERTURE_LIST_BUDGET_SECONDS", "3"))
    memory_budget = 64 * 1024 * 1024
    scenario = await scenarios.library_listing(tmp_path / "list.db", item_count)
    try:
        summaries, elapsed, peak = await _measured(scenario.run)
    finally:
        await scenario.close()

    assert len(summaries) == item_count
    assert elapsed <= time_budget, (elapsed, time_budget, item_count)
    assert peak <= memory_budget, (peak, memory_budget, item_count)
    payload = {
        "items": [s.model_dump(mode="json") for s in summaries],
        "total": item_count,
    }

    async def _endpoint(_request: Any) -> JSONResponse:
        return JSONResponse(payload)

    app = GZipMiddleware(
        Starlette(routes=[Route("/items", _endpoint)]), minimum_size=1024
    )
    wire_bytes = 0

    async def measure(scope: Any, receive: Any, send: Any) -> None:
        async def counting_send(message: Any) -> None:
            nonlocal wire_bytes
            if message["type"] == "http.response.body":
                wire_bytes += len(message.get("body", b""))
            await send(message)

        await app(scope, receive, counting_send)

    with TestClient(measure) as client:
        response = client.get("/items", headers={"Accept-Encoding": "gzip"})
    assert response.status_code == 200
    assert response.headers.get("content-encoding") == "gzip"
    assert wire_bytes < len(json.dumps(payload).encode()) // 3
