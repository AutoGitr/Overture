"""Fixtures of the collections service, with the source keys its sources need."""

lazy from datetime import date

lazy import pytest
lazy from pydantic import SecretStr

lazy from overture.config import Settings
lazy from overture.db.session import Database
lazy from overture.domain import MediaType
lazy from overture.integrations.proxy import ProxyClientManager
lazy from overture.repositories.libraries import LibraryRepository
lazy from overture.services.collections.service import CollectionsService
lazy from overture.services.needs import AssetNeeds
lazy from overture.utils.locks import KeyedLock
lazy from overture.utils.time import utc_now
lazy from tests.helpers.collection_fakes import (
    Art,
    FakeArrClient,
    FakeDownloads,
    Lists,
    Manager,
    Provider,
    Tmdb,
    settings_row,
)
lazy from tests.helpers.media_servers import (
    TEST_SERVER_ID,
    served_item,
)
lazy from tests.helpers.runtime_helpers import (
    NoopProviderRegistry,
    RecordingPublisher,
    make_remover,
    unused,
)
lazy from tests.helpers.term_helpers import assign


@pytest.fixture
def keyed_config(app_config: Settings) -> Settings:
    """The configuration with the TMDB and MDBList keys their sources need."""
    return app_config.model_copy(
        update={
            "TMDB_READ_ACCESS_TOKEN": SecretStr("tmdb"),
            "MDBLIST_API_KEY": SecretStr("mdblist"),
        }
    )


@pytest.fixture
async def manager(database: Database, keyed_config: Settings) -> Manager:
    provider = Provider(keyed_config)
    lists = Lists()
    tmdb = Tmdb()
    publisher = RecordingPublisher()
    art = Art()
    downloads = FakeDownloads()
    radarr = FakeArrClient(1, "4k")
    async with database.write_session() as session:
        # A sync records the server's libraries before anything else.
        await LibraryRepository(session).record(
            TEST_SERVER_ID, await provider.get_sections(), utc_now()
        )
        # Groups are optional here; the tests about requiring one turn it on.
        await session.merge(settings_row())
        items = [
            served_item(
                media_type=MediaType.MOVIE,
                title=title,
                year=year,
                release_date=date(year, 6, 1),
                tmdb_id=11 + index,
                server_item_id=f"m{index}",
                library_id="1:movies",
                studio="Studio",
                tmdb_collection_id=10,
            )
            for index, (title, year) in enumerate(
                (("First", 1995), ("Second", 2005), ("Manual", 2006))
            )
        ]
        show = served_item(
            media_type=MediaType.SHOW,
            title="Anime Series",
            year=2020,
            tmdb_id=11,
            server_item_id="s1",
            library_id="1:shows",
            studio="Studio",
        )
        session.add_all([*items, show])
        for item in items:
            await assign(session, item, genre=["Action"])
        await assign(session, show, genre=["Animation"])
        await session.flush()
        ids = [item.id or 0 for item in items]
    registry = NoopProviderRegistry(provider)
    asset_locks = KeyedLock[int | str]()
    service = CollectionsService(
        needs=AssetNeeds(database=database, provider_registry=registry),
        database=database,
        provider_registry=registry,
        publisher=publisher,
        downloads=downloads,
        asset_locks=asset_locks,
        proxy_clients=unused(ProxyClientManager),
        app_config=keyed_config,
        tmdb=tmdb,
        mdblist=lists,
        remover=make_remover(provider, app_config=keyed_config, database=database),
        art=art,
        radarr=radarr,
        sonarr=FakeArrClient(2, "anime"),
    )
    return Manager(
        service,
        provider,
        lists,
        tmdb,
        publisher,
        art,
        downloads,
        asset_locks,
        radarr,
        database,
        ids,
    )
