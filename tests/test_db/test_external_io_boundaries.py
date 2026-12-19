"""A single real connection remains available while artwork providers wait."""

lazy import asyncio
lazy from pathlib import Path
lazy from typing import Any, override

lazy import pytest
lazy from pydantic import SecretStr
lazy from sqlalchemy.ext.asyncio import create_async_engine

lazy from overture.config import Settings
lazy from overture.db import metadata
lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.models.media_item_copy import SeasonCopy
lazy from overture.db.models.season import Season
lazy from overture.db.session import Database, configure_sqlite
lazy from overture.domain import (
    ArtLanguageFilter,
    ArtType,
    CatalogMediaType,
    MediaType,
    ServerType,
)
lazy from overture.integrations.proxy import ProxyClientManager
lazy from overture.repositories.copies import CopyRepository
lazy from overture.services.art.candidates import ArtCandidates
lazy from overture.services.art.matcher import ArtMatcher
lazy from overture.services.downloads.queue import DownloadQueue
lazy from overture.services.image_workers import ImageWorkers
lazy from overture.services.removal import AssetRemover
lazy from overture.services.servers.identity import resolve_art_owners
lazy from overture.services.storage.assets import AssetStorage
lazy from overture.services.storage.image_cache import ImageCache
lazy from tests.helpers.media_servers import (
    TEST_SERVER_ID,
    copy_ids,
    seed_test_server,
    served_item,
)
lazy from tests.helpers.mediux import no_mediux
lazy from tests.helpers.runtime_helpers import (
    NoopProviderRegistry,
    NoopTmdb,
    RecordingPublisher,
    art_service,
    unused,
)


@pytest.mark.parametrize("art_type", [ArtType.POSTER, ArtType.SEASON_POSTER])
@pytest.mark.parametrize("discover", [False, True])
async def test_art_sources_release_connection_during_discovery_and_candidates(
    tmp_path: Path,
    app_config: Settings,
    art_type: ArtType,
    discover: bool,
) -> None:
    engine = configure_sqlite(
        create_async_engine(
            f"sqlite+aiosqlite:///{tmp_path / 'single.db'}",
            pool_size=1,
            max_overflow=0,
            pool_timeout=0.5,
        )
    )
    database = Database("", engine=engine)
    async with engine.begin() as connection:
        await connection.run_sync(metadata.create_all)
        await seed_test_server(connection, ["1"])
    app_config.TMDB_READ_ACCESS_TOKEN = SecretStr("test-key")
    discovery_started, discovery_release = asyncio.Event(), asyncio.Event()
    tmdb_started, server_started, candidates_release = (
        asyncio.Event(),
        asyncio.Event(),
        asyncio.Event(),
    )

    class Provider:
        server_type = ServerType.PLEX

        async def find_item_id(self, item: MediaItem) -> str:
            assert item.tmdb_id == 42
            discovery_started.set()
            await discovery_release.wait()
            return "parent"

        async def find_season_id(self, server_item_id: str, season_num: int) -> str:
            assert (server_item_id, season_num) == ("parent", 0)
            return "season"

        async def get_art_candidates(
            self, server_id: str, art_type: ArtType
        ) -> list[Any]:
            assert server_id == ("season" if art_type.owned_by_season else "parent")
            server_started.set()
            await candidates_release.wait()
            return []

    class Tmdb(NoopTmdb):
        @override
        async def art_candidates(
            self,
            media_type: MediaType | CatalogMediaType,
            tmdb_id: int,
            art_type: ArtType,
            *,
            season_num: int | None = None,
            language_filter: ArtLanguageFilter = ArtLanguageFilter.EN_NULL,
        ) -> list[Any]:
            assert tmdb_id == 42
            assert season_num == (0 if art_type.owned_by_season else None)
            tmdb_started.set()
            await candidates_release.wait()
            return []

    async with database.write_session() as session:
        session.add(
            served_item(
                id=1,
                title="Movie",
                media_type=MediaType.SHOW
                if art_type.owned_by_season
                else MediaType.MOVIE,
                tmdb_id=42,
                server_item_id=None if discover else "parent",
            )
        )
        if art_type.owned_by_season:
            session.add(Season(id=2, media_item_id=1, season_num=0))
            await session.flush()
            if not discover:
                session.add(
                    SeasonCopy(
                        season_id=2, server_id=TEST_SERVER_ID, server_item_id="season"
                    )
                )
    registry = NoopProviderRegistry(Provider())
    service = art_service(
        app_config=app_config,
        database=database,
        asset_storage=AssetStorage(app_config=app_config),
        matcher=unused(ArtMatcher),
        image_workers=unused(ImageWorkers),
        downloads=unused(DownloadQueue),
        publisher=RecordingPublisher(),
        provider_registry=registry,
        candidates=ArtCandidates(
            database=database,
            provider_registry=registry,
            tmdb_client=Tmdb(),
            mediux=no_mediux(),
            app_config=app_config,
        ),
        image_clients=unused(ProxyClientManager),
        image_cache=unused(ImageCache),
        remover=AssetRemover(
            asset_storage=AssetStorage(app_config=app_config),
            provider_registry=registry,
            database=database,
        ),
    )

    async def unrelated_write() -> None:
        async with database.write_session() as session:
            item = await session.get(MediaItem, 1)
            assert item is not None
            item.monitored = False

    task = asyncio.create_task(
        service.get_sources(1, art_type, 2 if art_type.owned_by_season else None)
    )
    try:
        if discover:
            await asyncio.wait_for(discovery_started.wait(), 2)
            await asyncio.wait_for(unrelated_write(), 1)
            discovery_release.set()
        await asyncio.wait_for(
            asyncio.gather(tmdb_started.wait(), server_started.wait()), 2
        )
        await asyncio.wait_for(unrelated_write(), 1)
        candidates_release.set()
        await asyncio.wait_for(task, 2)
        async with database.read_session() as session:
            item = await session.get(MediaItem, 1)
            assert item is not None
            assert item.monitored is False
            # What a lookup finds is kept for a season of a title a server
            # holds; a title no sync found waits for one to record it.
            assert await copy_ids(session) == ({} if discover else {1: "parent"})
            if art_type.owned_by_season:
                copies = await CopyRepository(session).season_copies(2)
                assert copies == ({} if discover else {TEST_SERVER_ID: "season"})
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await engine.dispose()


@pytest.mark.parametrize("change", ["delete", "new_identity", "unrelated"])
async def test_a_season_id_found_by_asking_is_reread_before_it_is_kept(
    database: Database, change: str
) -> None:
    async with database.write_session() as session:
        session.add(
            served_item(
                id=1,
                title="Show",
                media_type=MediaType.SHOW,
                tmdb_id=42,
                server_item_id="parent",
            )
        )
        session.add(Season(id=2, media_item_id=1, season_num=1))

    class Provider:
        async def find_season_id(self, show_id: str, season_num: int) -> str:
            # A concurrent application writer commits while the provider is awaited.
            assert (show_id, season_num) == ("parent", 1)
            async with database.write_session() as session:
                current = await session.get(Season, 2)
                assert current is not None
                if change == "delete":
                    await session.delete(current)
                elif change == "new_identity":
                    session.add(
                        SeasonCopy(
                            season_id=2,
                            server_id=TEST_SERVER_ID,
                            server_item_id="newer",
                        )
                    )
                else:
                    current.title = "Edited while discovering"
            return "discovered"

    owners = await asyncio.wait_for(
        resolve_art_owners(
            1,
            ArtType.SEASON_POSTER,
            2,
            database=database,
            provider_registry=NoopProviderRegistry(Provider()),
        ),
        2,
    )
    found = {"delete": None, "new_identity": "newer", "unrelated": "discovered"}[change]
    assert [owner.server_item_id for owner in owners] == ([found] if found else [])
    async with database.read_session() as session:
        copies = await CopyRepository(session).season_copies(2)
    assert copies == ({TEST_SERVER_ID: found} if found else {})
