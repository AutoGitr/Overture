"""Fixtures of the collections service, with the source keys its sources need."""

lazy from datetime import date, datetime, tzinfo

lazy import pytest
lazy from pydantic import SecretStr

lazy from overture.config import Settings
lazy from overture.db.session import Database
lazy from overture.domain import MediaType
lazy from overture.repositories.libraries import LibraryRepository
lazy from overture.utils.locks import KeyedLock
lazy from overture.utils.time import utc_now
lazy from tests.helpers.collection_fakes import (
    Art,
    FakeArrClient,
    Lists,
    Manager,
    Provider,
    Tmdb,
    collections_service,
    settings_row,
)
lazy from tests.helpers.media_servers import (
    TEST_SERVER_ID,
    served_item,
)
lazy from tests.helpers.runtime_helpers import RecordingPublisher, idle_downloads
lazy from tests.helpers.term_helpers import assign


@pytest.fixture(autouse=True)
def mid_year(monkeypatch: pytest.MonkeyPatch) -> None:
    """Have collections sync in June, so a season in January is over on any day."""

    def june(timezone: tzinfo) -> datetime:
        return datetime(2026, 6, 15, 12, tzinfo=timezone)

    monkeypatch.setattr("overture.services.collections.rule_sync.local_now", june)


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
    downloads = idle_downloads()
    radarr = FakeArrClient(1, "4k")
    sonarr = FakeArrClient(2, "anime")
    asset_locks = KeyedLock[int | str]()
    async with database.write_session() as session:
        # A sync records the server's libraries before anything else.
        await LibraryRepository(session).record(
            TEST_SERVER_ID, await provider.get_sections(), utc_now()
        )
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
    service = collections_service(
        database,
        keyed_config,
        provider,
        publisher=publisher,
        downloads=downloads,
        asset_locks=asset_locks,
        tmdb=tmdb,
        mdblist=lists,
        art=art,
        radarr=radarr,
        sonarr=sonarr,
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
        sonarr,
        database,
        ids,
    )
