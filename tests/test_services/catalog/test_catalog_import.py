"""Catalog imports validate a whole catalog before replacing the stored one."""

lazy import contextlib
lazy import gzip
lazy from pathlib import Path
lazy from typing import Any

lazy import httpx2
lazy import pytest
lazy from sqlalchemy.exc import SQLAlchemyError
lazy from sqlalchemy.ext.asyncio import async_sessionmaker
lazy from sqlmodel import select
lazy from sqlmodel.ext.asyncio.session import AsyncSession

lazy from overture.catalog_contract.contract import (
    PRESET_VERSION,
    SCHEMA_VERSION,
    dump_presets,
)
lazy from overture.config import Settings
lazy from overture.db.models.catalog import StoredEntry
lazy from overture.domain import JobKind, JobOutcome, LifecycleStatus
lazy from overture.jobs.registry import Jobs
lazy from overture.schemas.catalog import CatalogSyncStats
lazy from overture.services.catalog import importer, presets, remote
lazy from overture.services.catalog.service import CatalogService
lazy from overture.services.needs import AssetNeeds
lazy from overture.services.schedules.scheduler import SchedulerService
lazy from overture.services.schedules.store import CATALOG_SCHEDULE, load_schedule
lazy from overture.utils.errors import UnavailableError, UpstreamError
lazy from overture.utils.hashing import sha256_digest
lazy from tests.helpers.catalog_payloads import (
    Publish,
    catalog_jsonl,
    catalog_payload,
    import_catalog,
)
lazy from tests.helpers.publishers import NullEventPublisher
lazy from tests.helpers.runtime_helpers import (
    JobProbe,
    NoopProviderRegistry,
    database_for,
)


async def test_a_published_catalog_is_verified_and_unpacked(publish: Publish) -> None:
    content = catalog_jsonl(catalog_payload())
    compressed = gzip.compress(content)
    requested = publish("catalog.jsonl.gz", compressed)
    folder = f"/OvertureDB/v{SCHEMA_VERSION}"
    stats = CatalogSyncStats()

    downloaded = await importer.download(stats)

    digest = sha256_digest(compressed)
    assert downloaded == (digest, content)
    assert requested == [f"{folder}/SHA256SUMS", f"{folder}/catalog.jsonl.gz"]
    assert stats.catalog_url == remote.CATALOG_URL
    assert stats.catalog_bytes == len(compressed)
    assert stats.catalog_uncompressed_bytes == len(content)
    assert stats.schema_version == SCHEMA_VERSION

    requested.clear()
    assert await importer.download(stats, previous_sha256=digest) is None
    assert requested == [f"{folder}/SHA256SUMS"]


@pytest.mark.parametrize(
    ("content", "sha256", "message"),
    [
        (gzip.compress(b"{}"), "0" * 64, "SHA256SUMS verification"),
        (b"x" * 2000, None, "The catalog exceeds its size limit"),
        (gzip.compress(b"x" * 5000), None, "decompressed size limit"),
        (b"not gzip at all", None, "not one complete gzip"),
        (gzip.compress(b"{}")[0:-4], None, "not one complete gzip"),
        (gzip.compress(b"{}") + b"trailing", None, "not one complete gzip"),
        (gzip.compress(b"{}") * 2, None, "not one complete gzip"),
    ],
)
async def test_a_catalog_that_is_not_what_was_published_is_refused(
    publish: Publish,
    monkeypatch: pytest.MonkeyPatch,
    content: bytes,
    sha256: str | None,
    message: str,
) -> None:
    monkeypatch.setattr(remote, "MAX_CATALOG_COMPRESSED_BYTES", 1000)
    monkeypatch.setattr(remote, "MAX_CATALOG_UNCOMPRESSED_BYTES", 4000)
    publish("catalog.jsonl.gz", content, sha256=sha256)
    with pytest.raises(UpstreamError, match=message):
        await importer.download(CatalogSyncStats())


async def test_published_presets_are_verified_and_read(publish: Publish) -> None:
    preset = {
        "id": "charts",
        "preset_version": PRESET_VERSION,
        "name": "Charts",
        "category": "charts",
        "description": "Popular movies.",
        "groups": [],
        "collections": [{"title": "Trending"}],
    }
    payload = dump_presets(
        {"generated_at": "2026-11-01T00:00:00Z", "source_revision": "a" * 40}, [preset]
    )
    publish("presets.json", payload)
    header, read = await presets.fetch_presets()
    assert header["source_revision"] == "a" * 40
    assert read == [preset]

    publish("presets.json", payload, sha256="0" * 64)
    with pytest.raises(UpstreamError, match="failed SHA256SUMS verification"):
        await presets.fetch_presets()
    publish("presets.json", b"not presets")
    with pytest.raises(UpstreamError):
        await presets.fetch_presets()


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


@pytest.mark.parametrize("failure", ["validation", "private_url", "database", None])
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
        jobs=Jobs(NullEventPublisher(), database=database),
        publisher=NullEventPublisher(),
        app_config=app_config,
        database=database,
        config_dir=tmp_path,
        needs=AssetNeeds(
            database=database,
            provider_registry=NoopProviderRegistry(),
        ),
    )
    async with isolated_session_factory() as session:
        await import_catalog(session, catalog_payload())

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
    elif failure == "private_url":
        incoming["entries"][1]["poster_url"] = "https://127.0.0.1/private.jpg"

    async def download(
        stats: CatalogSyncStats, *, previous_sha256: str | None
    ) -> tuple[str, bytes]:
        assert previous_sha256 is None
        stats.catalog_url = "https://catalog.test/catalog.jsonl.gz"
        stats.schema_version = SCHEMA_VERSION
        return "a" * 64, catalog_jsonl(incoming)

    monkeypatch.setattr(importer, "download", download)
    if failure == "database":
        replace = importer.replace

        async def failing_replace(*args: Any, **kwargs: Any) -> None:
            await replace(*args, **kwargs)
            raise SQLAlchemyError("Injected write failure before commit")

        monkeypatch.setattr(importer, "replace", failing_replace)

    probe = JobProbe(JobKind.CATALOG_SYNC, database)
    with contextlib.suppress(SQLAlchemyError):
        await probe.run(service.run_sync)
    terminal = probe.terminal()
    assert terminal.status == ("failed" if failure else "completed")
    async with isolated_session_factory() as session:
        rows = (await session.exec(select(StoredEntry))).all()
        assert {row.entry["title"] for row in rows} == (
            {"Breaking Bad", "Heat"}
            if failure
            else {"Updated show", "Updated movie", "Saga"}
        )
        schedule = await load_schedule(session, CATALOG_SCHEDULE)
        assert schedule.payload.last_status == ("failed" if failure else "success")
        assert bool(schedule.payload.last_synced_at) is (failure is None)
        stats = schedule.payload.last_stats
        assert stats is not None
        assert (stats.items, stats.collections) == ((0, 0) if failure else (2, 1))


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
            jobs=Jobs(NullEventPublisher(), database=database),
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
        stats: CatalogSyncStats, *, previous_sha256: str | None = None
    ) -> tuple[str, bytes] | None:
        downloads.append(previous_sha256)
        if previous_sha256 == digest:
            return None
        stats.catalog_url = "https://catalog.test/catalog.jsonl.gz"
        stats.schema_version = SCHEMA_VERSION
        return digest, catalog_jsonl(catalog_payload())

    monkeypatch.setattr(importer, "download", download)

    async def scheduled(service: CatalogService) -> list[JobOutcome]:
        probe = JobProbe(JobKind.CATALOG_SYNC, database)
        assert probe.slot.start(service.run_sync, schedule="Automatic sync")
        await probe.slot.wait_idle()
        assert probe.terminal().status is LifecycleStatus.COMPLETED
        return list(probe.terminal().log_outcomes)

    assert JobOutcome.UNCHANGED not in await scheduled(service)
    assert downloads == [None]

    assert JobOutcome.UNCHANGED in await scheduled(service)
    assert downloads == [None, digest]

    manual = JobProbe(JobKind.CATALOG_SYNC, database)
    await manual.run(service.run_sync)
    assert manual.terminal().status is LifecycleStatus.COMPLETED
    assert downloads == [None, digest, None]

    # Another release reads the same catalog its own way, so imports it again.
    assert JobOutcome.UNCHANGED not in await scheduled(release("1.1.0"))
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
