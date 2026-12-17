"""Catalog imports validate and resolve a complete snapshot before replacing it."""

lazy import asyncio
lazy import gzip
lazy from collections import Counter
lazy from pathlib import Path
lazy from typing import Any

lazy import httpx2
lazy import pytest
lazy from sqlalchemy.exc import SQLAlchemyError
lazy from sqlalchemy.ext.asyncio import async_sessionmaker
lazy from sqlmodel import select
lazy from sqlmodel.ext.asyncio.session import AsyncSession

lazy from overture.catalog_contract.contract import SCHEMA_VERSION, Entry
lazy from overture.config import Settings
lazy from overture.db.models.catalog import CatalogItem
lazy from overture.schemas.catalog import CatalogSyncStats
lazy from overture.services.catalog import remote, staging
lazy from overture.services.catalog.service import CatalogService
lazy from overture.services.needs import AssetNeeds
lazy from overture.services.schedules.scheduler import SchedulerService
lazy from overture.services.schedules.store import CATALOG_SCHEDULE, load_schedule
lazy from overture.utils.errors import UnavailableError, UpstreamError
lazy from overture.utils.hashing import sha256_digest
lazy from overture.utils.time import utc_now
lazy from tests.helpers.catalog_payloads import (
    catalog_jsonl,
    catalog_payload,
)
lazy from tests.helpers.publishers import NullEventPublisher
lazy from tests.helpers.runtime_helpers import (
    JobProbe,
    NoopProviderRegistry,
    database_for,
)


@pytest.mark.parametrize(
    "content",
    [
        gzip.compress(b"{}")[0:-4],
        gzip.compress(b"{}") + b"trailing",
        gzip.compress(b"{}") * 2,
    ],
)
async def test_gzip_requires_one_complete_bounded_stream(
    content: bytes, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    checksums = f"{sha256_digest(content)}  catalog.jsonl.gz\n".encode()
    transport = httpx2.MockTransport(
        lambda request: httpx2.Response(
            200,
            content=checksums if request.url.path.endswith("/SHA256SUMS") else content,
        )
    )
    monkeypatch.setattr(
        remote,
        "CATALOG_URL",
        "https://catalog.test/catalog.jsonl.gz",
    )

    def mock_client(**_kwargs: object) -> httpx2.AsyncClient:
        return httpx2.AsyncClient(transport=transport)

    monkeypatch.setattr(staging, "create_client", mock_client)
    with pytest.raises(UpstreamError, match="not one complete gzip"):
        await staging.download(tmp_path / "catalog.jsonl", CatalogSyncStats())


@pytest.mark.parametrize(
    ("answer", "kind", "reason"),
    [
        (httpx2.Response(404), UpstreamError, "HTTP 404"),
        (httpx2.ConnectError("refused"), UnavailableError, "ConnectError"),
    ],
)
async def test_a_failed_download_says_what_failed_and_why(
    answer: httpx2.Response | Exception, kind: type[UpstreamError], reason: str
) -> None:
    def handler(_request: httpx2.Request) -> httpx2.Response:
        if isinstance(answer, Exception):
            raise answer
        return answer

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(handler)) as client:
        with pytest.raises(kind) as raised:
            await remote.read_bounded(
                client, "https://catalog.test/a", 10, name="The file"
            )
    assert str(raised.value) == f"The file could not be downloaded: {reason}"


async def test_url_checks_deduplicate_urls_and_dns_with_bounded_concurrency(
    monkeypatch: pytest.MonkeyPatch, *, app_config: Settings
) -> None:
    calls: Counter[str] = Counter()
    active = peak = 0

    async def resolve(host: str, *_args: Any, **_kwargs: Any) -> list[Any]:
        nonlocal active, peak
        calls[host] += 1
        active += 1
        peak = max(active, peak)
        await asyncio.sleep(0)
        active -= 1
        return [(2, 1, 6, "", ("93.184.216.34", 0))]

    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", resolve)
    movie: Entry = catalog_payload()["entries"][1]
    entries: list[Entry] = [
        {
            **movie,
            "tmdb_id": index + 1,
            "poster_url": f"https://art{index % 20}.test/{index % 40}.jpg",
            "background_url": f"https://art{index % 20}.test/{index % 40}.jpg",
        }
        for index in range(80)
    ]
    await remote.check_catalog_urls(entries, app_config=app_config)
    assert 1 < peak <= 16
    assert calls == Counter({f"art{index}.test": 1 for index in range(20)})
    await remote.check_catalog_urls(entries, app_config=app_config)
    assert set(calls.values()) == {2}


@pytest.mark.parametrize("failure", ["validation", "unsafe_url", "database", None])
async def test_catalog_replacement_is_atomic(
    failure: str | None,
    isolated_session_factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    app_config: Settings,
) -> None:
    database = database_for(isolated_session_factory)
    service = CatalogService(
        app_version="1.0.0",
        scheduler=SchedulerService(app_config=app_config),
        publisher=NullEventPublisher(),
        app_config=app_config,
        database=database,
        config_dir=tmp_path,
        needs=AssetNeeds(
            database=database,
            provider_registry=NoopProviderRegistry(),
        ),
    )
    original = catalog_payload()
    original_path = tmp_path / "original.jsonl"
    original_stage = tmp_path / "original.sqlite"
    original_path.write_bytes(catalog_jsonl(original))
    await staging.prepare(original_path, original_stage, app_config=app_config)
    async with isolated_session_factory() as session:
        await staging.replace(session, original_stage, utc_now(), CatalogSyncStats())
        await session.commit()

    incoming = catalog_payload()
    incoming["entries"][0]["title"] = "Updated show"
    incoming["entries"][1]["title"] = "Updated movie"
    incoming["entries"].append(
        {
            "media_type": "collection",
            "title": "Saga",
            "tmdb_id": 10,
            "poster_url_individual": None,
            "poster_url_matte": None,
            "poster_url_overlay": None,
            "background_url": None,
            "youtube_id_overturedb": None,
            "youtube_id_themerrdb": "JG5OsfOuEy0",
        }
    )
    if failure == "validation":
        incoming["entries"][1]["tmdb_id"] = 0
    elif failure == "unsafe_url":
        incoming["entries"][1]["poster_url"] = "https://127.0.0.1/private.jpg"

    async def download(
        path: Path, stats: CatalogSyncStats, *, previous_sha256: str | None
    ) -> str:
        assert previous_sha256 is None
        await asyncio.to_thread(path.write_bytes, catalog_jsonl(incoming))
        stats.catalog_url = "https://catalog.test/catalog.jsonl.gz"
        stats.schema_version = SCHEMA_VERSION
        return "a" * 64

    monkeypatch.setattr(staging, "download", download)
    if failure == "database":
        replace = staging.replace

        async def failing_replace(*args: Any, **kwargs: Any) -> None:
            await replace(*args, **kwargs)
            raise SQLAlchemyError("Injected write failure before commit")

        monkeypatch.setattr(staging, "replace", failing_replace)

    probe = JobProbe(lifecycle=service.job.lifecycle)
    await service.run_sync(probe.context)
    terminal = probe.terminal()
    event = terminal.event
    payload = terminal.payload.model_dump(mode="json")
    assert event == ("catalog.sync.failed" if failure else "catalog.sync.completed")
    async with isolated_session_factory() as session:
        rows = (await session.exec(select(CatalogItem))).all()
        assert {row.title for row in rows} == (
            {"Breaking Bad", "Heat"} if failure else {"Updated show", "Updated movie"}
        )
        schedule = await load_schedule(session, CATALOG_SCHEDULE)
        assert schedule.payload.last_status == ("failed" if failure else "success")
        assert bool(schedule.payload.last_synced_at) is (failure is None)
        imported = {name: payload["stats"][name] for name in ("items", "collections")}
        assert imported == (
            {"items": 0, "collections": 0}
            if failure
            else {"items": 2, "collections": 1}
        )


async def test_scheduled_sync_skips_a_catalog_this_release_imported(
    isolated_session_factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    app_config: Settings,
) -> None:
    database = database_for(isolated_session_factory)

    def release(version: str) -> CatalogService:
        return CatalogService(
            app_version=version,
            scheduler=SchedulerService(app_config=app_config),
            publisher=NullEventPublisher(),
            app_config=app_config,
            database=database,
            config_dir=tmp_path,
            needs=AssetNeeds(
                database=database,
                provider_registry=NoopProviderRegistry(),
            ),
        )

    service = release("1.0.0")
    digest = "b" * 64
    downloads: list[str | None] = []

    async def download(
        path: Path, stats: CatalogSyncStats, *, previous_sha256: str | None = None
    ) -> str | None:
        downloads.append(previous_sha256)
        if previous_sha256 == digest:
            return None
        await asyncio.to_thread(path.write_bytes, catalog_jsonl(catalog_payload()))
        stats.catalog_url = "https://catalog.test/catalog.jsonl.gz"
        stats.schema_version = SCHEMA_VERSION
        return digest

    monkeypatch.setattr(staging, "download", download)

    first = JobProbe(lifecycle=service.job.lifecycle)
    await service.run_sync(first.context, scheduled=True)
    assert first.terminal().event == "catalog.sync.completed"
    assert downloads == [None]

    second = JobProbe(lifecycle=service.job.lifecycle)
    await service.run_sync(second.context, scheduled=True)
    terminal = second.terminal()
    event = terminal.event
    payload = terminal.payload.model_dump(mode="json")
    assert event == "catalog.sync.completed"
    assert downloads == [None, digest]
    assert payload["stats"]["items"] == 2
    assert payload["log"]["outcome"] == "Unchanged"

    manual = JobProbe(lifecycle=service.job.lifecycle)
    await service.run_sync(manual.context)
    assert manual.terminal().event == "catalog.sync.completed"
    assert downloads == [None, digest, None]

    # Another release reads the same catalog its own way, so imports it again.
    upgraded = release("1.1.0")
    after_upgrade = JobProbe(lifecycle=upgraded.job.lifecycle)
    await upgraded.run_sync(after_upgrade.context, scheduled=True)
    assert (
        after_upgrade.terminal().payload.model_dump(mode="json")["log"]["outcome"]
        != "Unchanged"
    )
    assert downloads == [None, digest, None, None]


async def test_a_checksum_file_must_be_small_and_list_the_artifact() -> None:
    sums = f"not a checksum\n{'0' * 64}  other.json\n".encode()
    transport = httpx2.MockTransport(
        lambda _request: httpx2.Response(200, content=sums)
    )
    async with httpx2.AsyncClient(transport=transport) as client:
        with pytest.raises(UpstreamError, match=r"does not list catalog\.jsonl\.gz"):
            await remote.fetch_expected_sha256(
                client, "https://catalog.test/catalog.jsonl.gz"
            )
        with pytest.raises(UpstreamError, match="exceeds its size limit"):
            await remote.read_bounded(
                client, "https://catalog.test/SHA256SUMS", 10, name="SHA256SUMS"
            )


async def test_a_catalog_linking_into_the_network_is_refused(
    app_config: Settings,
) -> None:
    movie: Entry = catalog_payload()["entries"][1]
    with pytest.raises(UpstreamError, match="unsafe or contains credentials"):
        await remote.check_catalog_urls(
            [{**movie, "poster_url": "https://private.test/poster.jpg"}],
            app_config=app_config,
        )
