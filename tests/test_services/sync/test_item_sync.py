"""Reconciling one title as a server lists it."""

lazy from dataclasses import replace

lazy from sqlmodel.ext.asyncio.session import AsyncSession

lazy from overture.db.models.library import Library
lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.models.media_server import MediaServer
lazy from overture.domain import AutoUnmonitor, MediaType
lazy from overture.media_servers.adapters import ServerItem, ServerSeason
lazy from overture.repositories.seasons import SeasonRepository
lazy from overture.services.sync import item_sync as module
lazy from tests.helpers.runtime_helpers import row_id


async def test_a_second_server_fills_in_a_show_the_lead_describes(
    db_session: AsyncSession,
) -> None:
    db_session.add(MediaServer(id=2, key="b", title="B", identity="plex:b"))
    await db_session.flush()
    db_session.add(
        Library(id="2:1", media_type=MediaType.SHOW, server_id=2, title="Shows")
    )
    await db_session.flush()

    def listed(
        library: str, folder: str, *seasons: int, title: str = "Show"
    ) -> ServerItem:
        return ServerItem(
            id=f"show-{library}",
            title=title,
            year=2020,
            guids={"tmdb": "5"},
            media_type=MediaType.SHOW,
            poster_url=None,
            background_url=None,
            library_id=library,
            folder_path=folder,
            seasons=[
                ServerSeason(num=n, title=f"Season {n}", episode_count=1)
                for n in seasons
            ],
        )

    show: MediaItem | None = None
    for place, item in (
        (module.CopyPlace(1, lead=True), listed("1:1", "/shows/Show", 1)),
        # A server may leave the title out; the one known stays.
        (module.CopyPlace(1, lead=True), listed("1:1", "/shows/Show", 1, title="")),
        (
            module.CopyPlace(2, lead=False),
            listed("2:1", "/elsewhere/Show", 1, 2, title="Other name"),
        ),
    ):
        result = await module.sync_item(
            db_session, place, item, {}, show, auto_unmonitor=AutoUnmonitor.OFF
        )
        await db_session.flush()
        show = await db_session.get_one(MediaItem, result.item_id)
        assert (show.title, show.folder_path) == ("Show", "/shows/Show")

    assert show is not None
    seasons = await SeasonRepository(db_session).map_by_number_for_item(row_id(show))
    assert sorted(seasons) == [1, 2]


async def test_a_movie_takes_the_franchise_its_server_names(
    db_session: AsyncSession,
) -> None:
    result = await module.sync_item(
        db_session,
        module.CopyPlace(1, lead=True),
        ServerItem(
            id="m1",
            title="Movie",
            year=2020,
            guids={"tmdb": "5", "tmdbcollection": "10"},
            media_type=MediaType.MOVIE,
            poster_url=None,
            background_url=None,
            library_id="1:1",
        ),
        {},
        None,
        auto_unmonitor=AutoUnmonitor.OFF,
    )

    movie = await db_session.get_one(MediaItem, result.item_id)
    assert movie.tmdb_collection_id == 10


async def test_a_second_servers_movie_keeps_what_the_lead_describes(
    db_session: AsyncSession,
) -> None:
    movie = ServerItem(
        id="m1",
        title="Movie",
        year=2020,
        guids={"tmdb": "5"},
        media_type=MediaType.MOVIE,
        poster_url=None,
        background_url=None,
        library_id="1:1",
        folder_path="/movies/Movie",
    )
    first = await module.sync_item(
        db_session,
        module.CopyPlace(1, lead=True),
        movie,
        {},
        None,
        auto_unmonitor=AutoUnmonitor.OFF,
    )
    await db_session.flush()
    held = await db_session.get_one(MediaItem, first.item_id)

    await module.sync_item(
        db_session,
        module.CopyPlace(1, lead=False),
        replace(movie, title="Other name"),
        {},
        held,
        auto_unmonitor=AutoUnmonitor.OFF,
    )

    assert held.title == "Movie"
