"""HTTP evidence for services bound to an application's database and collaborators."""

lazy from datetime import UTC, datetime
lazy from io import BytesIO
lazy from pathlib import Path
lazy from typing import override
lazy from zoneinfo import ZoneInfo

lazy import httpx2
lazy import pytest
lazy from PIL import Image

lazy from overture.config import Settings
lazy from overture.db.ledger import read_asset, select_art
lazy from overture.db.models.catalog import CatalogItem
lazy from overture.db.models.download_job import DownloadJob
lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.session import Database
lazy from overture.dependencies import get_library
lazy from overture.domain import ArtType, MediaType, ServerAsset, ServerType
lazy from overture.integrations.proxy import ProxyClientManager
lazy from overture.integrations.tmdb import TMDBClient
lazy from overture.jobs.gate import LibraryGate
lazy from overture.main import create_app
lazy from overture.runtime_paths import image_cache_path, uploads_path
lazy from overture.schemas.art import ArtCandidate
lazy from overture.schemas.common import MonitoredResponse
lazy from overture.services.auth.credentials import CSRF_COOKIE, CSRF_HEADER
lazy from overture.services.catalog.service import CatalogService
lazy from overture.services.downloads.queue import DownloadQueue
lazy from overture.services.image_workers import ImageWorkers
lazy from overture.services.library import LibraryService
lazy from overture.services.local_assets.service import LocalAssets
lazy from overture.services.needs import AssetNeeds
lazy from overture.services.schedules.scheduler import SchedulerService
lazy from overture.services.servers.copies import ServerCopies
lazy from overture.services.storage.assets import AssetStorage
lazy from overture.services.storage.image_cache import ImageCache
lazy from overture.services.sync.engine import SyncEngine
lazy from overture.services.sync.runner import CollectionGroupRunner
lazy from overture.utils.art_urls import PublicArtUrl
lazy from overture.utils.image_fetch import MAX_IMAGE_BYTES
lazy from overture.utils.locks import KeyedLock
lazy from overture.utils.time import utc_now
lazy from tests.helpers.collection_helpers import stored_collection
lazy from tests.helpers.factories import png_header
lazy from tests.helpers.media_servers import served_item
lazy from tests.helpers.runtime_helpers import (
    NoopProviderRegistry,
    NoopYoutube,
    RecordingPublisher,
    make_downloads,
    make_runtime,
    unused,
)


class Provider:
    server_type = ServerType.PLEX

    async def get_art_candidates(
        self, server_id: str, art_type: ArtType
    ) -> list[ArtCandidate]:
        assert (server_id, art_type) == ("movie-1", ArtType.POSTER)
        return [
            ArtCandidate(url="https://images.test/poster.jpg", width=100, height=150)
        ]


async def test_http_services_use_bound_database_events_and_queue(
    tmp_path: Path,
    app_config: Settings,
    database: Database,
) -> None:
    events = RecordingPublisher()
    registry = NoopProviderRegistry(Provider())
    downloads = make_downloads(
        events,
        provider_registry=registry,
        asset_storage=AssetStorage(app_config=app_config),
        image_workers=unused(ImageWorkers),
        image_clients=unused(ProxyClientManager),
        youtube_resolver=NoopYoutube(),
        app_config=app_config,
        database=database,
    ).queue
    catalog = CatalogService(
        app_version="1.0.0",
        scheduler=SchedulerService(app_config=app_config),
        publisher=events,
        app_config=app_config,
        database=database,
        config_dir=tmp_path,
        needs=AssetNeeds(
            database=database,
            provider_registry=NoopProviderRegistry(),
        ),
    )
    runtime = make_runtime(
        config_dir=tmp_path,
        app_config=app_config,
        database=database,
        events=events,
        provider_registry=registry,
        downloads=downloads,
        catalog=catalog,
    )
    async with database.write_session() as session:
        item = served_item(
            id=1,
            title="Bound movie",
            media_type=MediaType.MOVIE,
            tmdb_id=42,
            server_item_id="movie-1",
            folder_path="/media/Bound movie",
            monitored=True,
        )
        select_art(
            item, ServerAsset.POSTER, PublicArtUrl("https://images.test/old.jpg")
        )
        session.add(item)
        session.add(
            stored_collection(
                server_item_id="collection-1",
                media_type=MediaType.MOVIE,
                title="Collection",
                last_synced_at=utc_now(),
            )
        )
        session.add(
            CatalogItem(
                media_type=MediaType.MOVIE,
                tmdb_id=42,
                title="Curated movie",
                poster_url="https://images.test/curated.jpg",
            )
        )

    app = create_app(runtime)
    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app), base_url="http://test"
    ) as client:
        assert (
            await client.get("/api/library/items/1/art/poster/sources")
        ).status_code == 401
        client.cookies.set(
            "overture_token",
            (await runtime.auth.new_session()).token.get_secret_value(),
        )
        assert (await client.patch("/api/library/items/1/monitored")).status_code == 403
        client.cookies.set(CSRF_COOKIE, "test-csrf")
        client.headers[CSRF_HEADER] = "test-csrf"
        sources = await client.get("/api/library/items/1/art/poster/sources")
        assert sources.status_code == 200
        assert (
            sources.json()["sources"]["Plex"][0]["url"]
            == "https://images.test/poster.jpg"
        )
        assert (
            await client.get("/api/library/items/999/art/poster/sources")
        ).status_code == 404
        assert (
            await client.get("/api/library/items/1/art/banner/sources")
        ).status_code == 422
        cleared = await client.delete("/api/library/items/1/art/poster")
        assert cleared.json() == {"status": "cleared"}
        monitored = await client.patch(
            "/api/library/items/1/monitored", json={"monitored": False}
        )
        assert monitored.json() == {"monitored": False}
        queued = await client.put(
            "/api/library/items/1/theme", json={"youtube_id": "abcdefghijk"}
        )
        assert queued.status_code == 200
        queued_selection = queued.json()["selection"]
        assert queued_selection["status"] == "enqueued"
        duplicate = await client.put(
            "/api/library/items/1/theme", json={"youtube_id": "abcdefghijk"}
        )
        assert duplicate.json()["selection"] == {
            **queued_selection,
            "status": "existing",
        }
        # The seeded collection came from the server, so it waits to be adopted.
        collection = await client.patch(
            "/api/collections/1/monitored?media_type=movie",
            json={"monitored": False},
        )
        assert collection.status_code == 409
        record = await client.get("/api/catalog/items/1/record")
        assert record.status_code == 200
        assert record.json()["item"]["title"] == "Curated movie"
        missing_sources = await client.get("/api/catalog/items/999/sources")
        assert missing_sources.status_code == 200
        assert missing_sources.json() == {
            "found": False,
            "item": None,
            "seasons": [],
        }

    async with database.read_session() as session:
        saved = await session.get(MediaItem, 1)
        assert saved is not None
        assert saved.monitored is False
        assert read_asset(saved, ServerAsset.POSTER).url is None
        job = await session.get(DownloadJob, queued_selection["job_id"])
        assert job is not None
        assert job.media_item_id == 1
    updates = events.payloads("library.item.upserted")
    assert [update["source"] for update in updates] == [
        "art.remove",
        "library.monitored",
    ]
    assert updates[-1]["item"]["monitored"] is False
    assert updates[-1]["item"]["assets"]["poster"]["url"] is None
    snapshots = await downloads.snapshot_events()
    assert [event.job.id for event in snapshots] == [queued_selection["job_id"]]


async def test_http_domain_dependency_can_be_substituted(
    tmp_path: Path, app_config: Settings, database: Database
) -> None:
    class Substitute(LibraryService):
        @override
        async def set_monitored(
            self, item_id: int, *, monitored: bool
        ) -> MonitoredResponse:
            assert (item_id, monitored) == (47, False)
            return MonitoredResponse(monitored=True)

    runtime = make_runtime(
        config_dir=tmp_path, app_config=app_config, database=database
    )
    substitute = Substitute(
        downloads=runtime.downloads,
        database=database,
        publisher=RecordingPublisher(),
        asset_storage=unused(AssetStorage),
        image_cache=unused(ImageCache),
        provider_registry=NoopProviderRegistry(),
        proxy_clients=unused(ProxyClientManager),
        art=runtime.art,
        themes=runtime.themes,
        remover=runtime.remover,
    )
    app = create_app(runtime)
    app.dependency_overrides[get_library] = lambda: substitute
    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app),
        base_url="http://test",
        cookies={
            "overture_token": (
                await runtime.auth.new_session()
            ).token.get_secret_value(),
            CSRF_COOKIE: "test-csrf",
        },
        headers={CSRF_HEADER: "test-csrf"},
    ) as client:
        response = await client.patch(
            "/api/library/items/47/monitored", json={"monitored": False}
        )
    assert response.status_code == 200
    assert response.json() == {"monitored": True}


@pytest.mark.parametrize("timezone", ["UTC", "Europe/Stockholm"])
@pytest.mark.parametrize("month", [1, 7])
async def test_sync_http_timezone_matches_scheduler_in_winter_and_summer(
    tmp_path: Path,
    app_config: Settings,
    database: Database,
    timezone: str,
    month: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app_config.TZ = timezone

    class FrozenDateTime:
        @classmethod
        def now(cls, _tz: object) -> datetime:
            return datetime(2026, month, 15, tzinfo=UTC)

    monkeypatch.setattr("overture.utils.time.datetime", FrozenDateTime)
    scheduler = SchedulerService(app_config=app_config)
    engine = SyncEngine(
        tmdb_client=unused(TMDBClient),
        config_dir=tmp_path,
        downloads=unused(DownloadQueue),
        asset_locks=KeyedLock[int | str](),
        provider_registry=NoopProviderRegistry(),
        scheduler=scheduler,
        publisher=RecordingPublisher(),
        library_gate=LibraryGate(),
        local_assets=unused(LocalAssets),
        app_config=app_config,
        database=database,
        groups=unused(CollectionGroupRunner),
        server_copies=unused(ServerCopies),
    )
    runtime = make_runtime(
        config_dir=tmp_path, app_config=app_config, database=database, sync=engine
    )
    app = create_app(runtime)
    body = {
        "name": "Nightly",
        "enabled": True,
        "cron_expression": "0 4 * * *",
        "config": {"mode": "full", "library_ids": ["1:movies"]},
    }
    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app),
        base_url="http://test",
        cookies={
            "overture_token": (
                await runtime.auth.new_session()
            ).token.get_secret_value(),
            CSRF_COOKIE: "test-csrf",
        },
        headers={CSRF_HEADER: "test-csrf"},
    ) as client:
        created = await client.post("/api/sync/schedules", json=body)
        assert created.status_code == 201
        info = scheduler.job_info(
            f"saved_schedule:{created.json()['id']}", include_trigger=True
        )
        assert info.cron_expression == "0 4 * * *"
        response = await client.get("/api/sync/schedules")
        [listed] = response.json()
        displayed = datetime.fromisoformat(listed["next_run"]).astimezone(
            ZoneInfo(timezone)
        )
        assert displayed.strftime("%Y-%m-%d %H:%M") == f"2026-{month:02d}-15 04:00"
        assert (
            displayed.utcoffset()
            == datetime(2026, month, 15, 4, tzinfo=ZoneInfo(timezone)).utcoffset()
        )


async def test_art_uploads_take_the_image_file_as_the_body(
    tmp_path: Path,
    app_config: Settings,
    database: Database,
) -> None:
    buffer = BytesIO()
    Image.new("RGB", (20, 30), "red").save(buffer, format="PNG")
    runtime = make_runtime(
        config_dir=tmp_path, app_config=app_config, database=database
    )
    app = create_app(runtime)
    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app), base_url="http://test"
    ) as client:
        client.cookies.set(
            "overture_token",
            (await runtime.auth.new_session()).token.get_secret_value(),
        )
        client.cookies.set(CSRF_COOKIE, "test-csrf")
        client.headers[CSRF_HEADER] = "test-csrf"
        headers = {"Content-Type": "application/octet-stream"}

        kept = await client.post(
            "/api/art/uploads", content=buffer.getvalue(), headers=headers
        )
        refused = await client.post(
            "/api/art/uploads", content=b"not an image", headers=headers
        )
        too_many_pixels = await client.post(
            "/api/art/uploads", content=png_header(20_000, 20_000), headers=headers
        )
        too_large = await client.post(
            "/api/art/uploads",
            content=b"\0" * (MAX_IMAGE_BYTES + 1),
            headers=headers,
        )

    assert kept.status_code == 200
    assert kept.json()["width"] == 20
    assert ImageCache(
        image_cache_path(tmp_path), uploads_path(tmp_path), workers=ImageWorkers(1)
    ).has_original(kept.json()["upload_hash"])
    assert refused.status_code == 415
    assert too_many_pixels.status_code == 415
    assert too_large.status_code == 413
