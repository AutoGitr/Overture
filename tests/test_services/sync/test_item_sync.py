"""Reconciling one title as a server lists it."""

lazy from dataclasses import replace
lazy from datetime import UTC, date, datetime
lazy from typing import Any

lazy import pytest
lazy from sqlmodel import select
lazy from sqlmodel.ext.asyncio.session import AsyncSession

lazy from overture.db.ledger import FileFacts, local_file, read_asset, record_file
lazy from overture.db.models.library import Library
lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.models.media_item_copy import MediaItemCopy, SeasonCopy
lazy from overture.db.models.media_server import MediaServer
lazy from overture.domain import (
    CREDIT_KINDS,
    STREAM_KINDS,
    ArtType,
    AutoUnmonitor,
    MediaType,
    ServerAsset,
    TermKind,
)
lazy from overture.media_servers.adapters import (
    ServerItem,
    ServerSeason,
    StreamMetadata,
    image_version,
)
lazy from overture.repositories.copies import CopyRepository
lazy from overture.repositories.seasons import SeasonRepository
lazy from overture.repositories.terms import TermRepository
lazy from overture.services.sync import item_sync as module
lazy from overture.services.sync.item_sync import SyncItemResult
lazy from overture.utils.art_urls import PublicArtUrl
lazy from tests.helpers.media_servers import served_item
lazy from tests.helpers.runtime_helpers import row_id

MOVIE = ServerItem(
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


@pytest.fixture(autouse=True)
async def second_server(db_session: AsyncSession) -> None:
    """A server after the test server in MEDIA_SERVERS, with a library."""
    db_session.add(MediaServer(id=2, key="b", title="B", identity="plex:b"))
    await db_session.flush()
    db_session.add_all(
        [
            Library(id="2:1", media_type=MediaType.SHOW, server_id=2, title="Shows"),
            Library(id="2:2", media_type=MediaType.MOVIE, server_id=2, title="Movies"),
        ]
    )
    await db_session.flush()


async def sync(
    session: AsyncSession,
    item: ServerItem,
    known: MediaItem | None = None,
    *,
    server_id: int = 1,
    resolved: dict[str, PublicArtUrl] | None = None,
) -> tuple[MediaItem, SyncItemResult]:
    """Store *item* as the server lists it; server 1 comes before server 2."""
    result = await module.sync_item(
        session,
        item,
        resolved or {},
        known,
        server_id=server_id,
        earlier={1} - {server_id},
        auto_unmonitor=AutoUnmonitor.OFF,
    )
    await session.flush()
    return result.item, result


async def test_a_second_server_fills_in_a_show_the_lead_describes(
    db_session: AsyncSession,
) -> None:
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
    for server_id, item in (
        (1, listed("1:1", "/shows/Show", 1)),
        # A server may leave the title out; the one known stays.
        (1, listed("1:1", "/shows/Show", 1, title="")),
        (
            2,
            listed("2:1", "/elsewhere/Show", 1, 2, title="Other name"),
        ),
    ):
        show, _ = await sync(db_session, item, show, server_id=server_id)
        assert (show.title, show.folder_path) == ("Show", "/shows/Show")

    assert show is not None
    seasons = await SeasonRepository(db_session).map_by_number_for_item(row_id(show))
    assert sorted(seasons) == [1, 2]


@pytest.mark.parametrize(
    ("tmdb_id", "known", "franchise"), [("5", 5, 10), ("not a number", None, None)]
)
async def test_a_movie_takes_the_ids_its_server_names(
    db_session: AsyncSession, tmdb_id: str, known: int | None, franchise: int | None
) -> None:
    movie, _ = await sync(
        db_session, replace(MOVIE, guids={"tmdb": tmdb_id, "tmdbcollection": "10"})
    )

    assert (movie.tmdb_id, movie.tmdb_collection_id) == (known, franchise)


def described(serial: int) -> dict[str, Any]:
    """Facts a server gives a title, different for each *serial*."""
    return {
        "sort_title": f"Sort {serial}",
        "studio": f"Studio {serial}",
        "content_rating": f"PG-{serial}",
        "edition": f"Edition {serial}",
        "critic_rating": serial + 0.1,
        "audience_rating": serial + 0.2,
        "duration_seconds": serial * 60,
        "release_date": date(2020, 1, serial),
        "versions": serial,
    }


def played(serial: int) -> dict[str, Any]:
    """The play state and rating a server gives, different for each *serial*."""
    return {
        "user_rating": serial + 0.3,
        "plays": serial * 10,
        "last_played_at": datetime(2024, 1, serial, tzinfo=UTC),
        "unplayed": serial == 1,
        "in_progress": serial == 1,
    }


def streams(serial: int) -> StreamMetadata:
    return StreamMetadata(
        terms={kind: {f"{kind} {serial}", f"{kind} x"} for kind in STREAM_KINDS},
        hdr=serial == 1,
        dolby_vision=serial == 1,
        hdr10_plus=serial == 1,
        atmos=serial == 1,
        file_size_bytes=serial * 1000,
        bitrate_kbps=serial * 100,
    )


async def test_the_first_server_describes_a_title_and_each_keeps_its_own_play_state(
    db_session: AsyncSession,
) -> None:
    def listed(serial: int) -> ServerItem:
        return replace(
            MOVIE,
            id=f"m{serial}",
            title=f"Movie {serial}",
            library_id=("1:1", "2:2")[serial - 1],
            folder_path=f"/movies/{serial}",
            server_added_at=datetime(2023, 1, serial, tzinfo=UTC),
            genres=(f"Genre {serial}",),
            countries=(f"Country {serial}",),
            credits={kind: (f"{kind} {serial}",) for kind in CREDIT_KINDS},
            labels=(f"label {serial}",),
            background_url=f"https://server.test/{serial}?tag=b",
            credits_etag=f"etag {serial}",
            streams=streams(serial),
            **described(serial),
            **played(serial),
        )

    movie, added = await sync(db_session, listed(1))
    held, second = await sync(db_session, listed(2), movie, server_id=2)

    assert held is movie
    assert (added.created, second.created) == (True, False)
    # A copy on a further server changes nothing the library shows, but the
    # libraries it joins may be the successors of those it was in before.
    assert (second.changes, second.left_libraries) == ([], ("1:1",))
    facts = streams(1)
    expected = {
        **described(1),
        **played(1),
        "title": "Movie 1",
        "server_added_at": datetime(2023, 1, 1, tzinfo=UTC),
        "hdr": facts.hdr,
        "dolby_vision": facts.dolby_vision,
        "hdr10_plus": facts.hdr10_plus,
        "atmos": facts.atmos,
        "file_size_bytes": facts.file_size_bytes,
        "bitrate_kbps": facts.bitrate_kbps,
    }
    assert {name: getattr(movie, name) for name in expected} == expected
    terms = await TermRepository(db_session).held([row_id(movie)])
    assert terms[row_id(movie)] == {
        TermKind.GENRE: ["Genre 1"],
        TermKind.COUNTRY: ["Country 1"],
        **{kind: sorted(values) for kind, values in facts.terms.items()},
        **{kind: [f"{kind} 1"] for kind in CREDIT_KINDS},
    }
    copies = {
        copy.server_id: copy
        for copy in await CopyRepository(db_session).of_item(row_id(movie))
    }
    for serial, copy in copies.items():
        kept = {
            **played(serial),
            "server_item_id": f"m{serial}",
            "added_at": datetime(2023, 1, serial, tzinfo=UTC),
            "labels": [f"label {serial}"],
            "credits_etag": f"etag {serial}",
            "poster_version": None,
            "background_version": image_version(f"https://server.test/{serial}?tag=b"),
        }
        assert {name: getattr(copy, name) for name in kept} == kept
    assert sorted(copies) == [1, 2]


@pytest.mark.parametrize(
    ("known", "listed", "same"),
    [
        ({}, {}, True),
        ({"tmdb_id": 9}, {"folder_path": None}, False),
        ({"tmdb_id": None}, {"folder_path": "/movies/Other"}, False),
        # The names of one folder may differ in case between servers.
        ({"tmdb_id": None}, {"folder_path": "/Movies/MOVIE"}, True),
        # Without a folder on one side there is nothing to tell them apart by.
        ({"tmdb_id": None}, {"folder_path": None}, True),
        ({"tmdb_id": None, "folder_path": None}, {}, True),
    ],
)
async def test_a_server_item_naming_another_id_or_folder_is_another_title(
    db_session: AsyncSession,
    known: dict[str, Any],
    listed: dict[str, Any],
    *,
    same: bool,
) -> None:
    movie = served_item(
        **{
            "media_type": MediaType.MOVIE,
            "title": "Movie",
            "tmdb_id": 5,
            "folder_path": "/movies/Movie",
            "server_item_id": "m1",
        }
        | known
    )
    db_session.add(movie)
    await db_session.flush()
    item = replace(MOVIE, **listed)

    found = await module.find_existing_item(db_session, 1, item, ())
    kept = await module.find_kept_items(db_session, 1, [item])

    assert found is (movie if same else None)
    assert list(kept.values()) == ([movie] if same else [])


async def test_a_title_the_server_added_anew_takes_what_it_shows_now(
    db_session: AsyncSession,
) -> None:
    """A title deleted and added again on the server is a new item there."""
    urls = {
        name: PublicArtUrl(f"https://image.tmdb.org/t/p/original/{name}.jpg")
        for name in ("old", "new", "season-old", "season-new")
    }

    def listed(server_item_id: str, name: str, year: int) -> ServerItem:
        return replace(
            MOVIE,
            id=server_item_id,
            media_type=MediaType.SHOW,
            year=year,
            poster_url=name,
            seasons=[
                ServerSeason(
                    num=1,
                    title="Season 1",
                    episode_count=1,
                    poster_url=f"season-{name}",
                    server_item_id=f"{server_item_id}-1",
                )
            ],
        )

    def shown(show: MediaItem) -> tuple[int | None, str | None, str | None]:
        return (
            show.year,
            read_asset(show, ServerAsset.POSTER).url,
            read_asset(show.seasons[0], ServerAsset.SEASON_POSTER).url,
        )

    show, _ = await sync(db_session, listed("s1", "old", 2020), resolved=urls)
    await db_session.refresh(show, ["seasons"])
    before = (2020, urls["old"], urls["season-old"])
    assert shown(show) == before

    # The same item keeps what was chosen for the title.
    _, result = await sync(db_session, listed("s1", "new", 2021), show, resolved=urls)
    assert (shown(show), result.changes) == (before, [])

    _, result = await sync(db_session, listed("s2", "new", 2021), show, resolved=urls)

    assert shown(show) == (2021, urls["new"], urls["season-new"])
    assert len(result.changes) == 2
    [copy] = (await db_session.exec(select(SeasonCopy))).all()
    assert (copy.server_id, copy.server_item_id) == (1, "s2-1")


#: A movie with every fact a server lists, and a show with a season.
STORED_MOVIE = replace(
    MOVIE,
    poster_url="https://server.test/1?tag=a",
    background_url="https://server.test/1?tag=b",
    server_added_at=datetime(2023, 1, 1, tzinfo=UTC),
    genres=("Drama", "Action"),
    countries=("Sweden",),
    credits={kind: (f"{kind} 1",) for kind in CREDIT_KINDS},
    labels=("label",),
    credits_etag="etag",
    streams=streams(1),
    **described(1),
    **played(1),
)
SEASON = ServerSeason(num=1, title="Season 1", episode_count=3, server_item_id="s1")
STORED_SHOW = replace(
    MOVIE, media_type=MediaType.SHOW, genres=("Drama",), seasons=[SEASON]
)


@pytest.mark.parametrize(
    "listed",
    [
        {},
        {"seasons": [SEASON]},
        {"title": "Other"},
        {"guids": {"tmdb": "6"}},
        {"guids": {"tmdb": "5", "imdb": "tt5"}},
        {"id": "m2"},
        {"library_id": "1:2"},
        {"poster_url": "https://server.test/1?tag=c"},
        {"background_url": None},
        {"server_added_at": datetime(2023, 1, 2, tzinfo=UTC)},
        {"genres": ("Action", "Drama")},
        {"countries": ()},
        {"credits": {}},
        {"labels": ()},
        {"credits_etag": "other"},
        {"streams": None},
        {"seasons": []},
        {"seasons": [replace(SEASON, title="Other")]},
        {"seasons": [replace(SEASON, episode_count=4)]},
        {"seasons": [replace(SEASON, server_item_id="s2")]},
        {"seasons": [replace(SEASON, poster_url="/new?tag=d")]},
        {"seasons": [SEASON, ServerSeason(num=2)]},
        *({name: value} for name, value in (described(2) | played(2)).items()),
    ],
    ids=str,
)
async def test_a_title_is_stored_until_its_server_lists_anything_else(
    db_session: AsyncSession, listed: dict[str, Any]
) -> None:
    """Each fact a server lists is noticed, or a sync would never store it."""

    async def read() -> MediaItem:
        await db_session.commit()
        db_session.expunge_all()
        show = await module.find_existing_item(db_session, 1, changed, ())
        assert show is not None
        return show

    async def stored() -> bool:
        show = await read()
        held = await TermRepository(db_session).held([row_id(show)])
        db_session.expunge_all()
        return module.is_stored(
            show,
            held[row_id(show)],
            changed,
            {},
            server_id=1,
            earlier=(),
            auto_unmonitor=AutoUnmonitor.OFF,
        )

    before = STORED_SHOW if "seasons" in listed else STORED_MOVIE
    changed = replace(before, **listed)
    await sync(db_session, before)
    assert await stored() is (changed == before)

    await sync(db_session, changed, await read())
    assert await stored()


async def test_an_item_id_the_server_gives_another_title_leaves_the_one_it_was(
    db_session: AsyncSession,
) -> None:
    first, _ = await sync(db_session, MOVIE)
    other = replace(MOVIE, id="m2", guids={"tmdb": "6"}, folder_path="/movies/Other")
    second, _ = await sync(db_session, other)

    await sync(db_session, replace(other, id="m1"), second)

    [copy] = (await db_session.exec(select(MediaItemCopy))).all()
    assert (copy.media_item_id, copy.server_item_id) == (second.id, "m1")
    await db_session.refresh(first)
    assert first.server_removed_at is not None


async def test_a_moved_folder_holds_none_of_the_files_seen_in_the_old_one(
    db_session: AsyncSession,
) -> None:
    listed = replace(
        MOVIE,
        media_type=MediaType.SHOW,
        seasons=[ServerSeason(num=1, title="Season 1", episode_count=1)],
    )
    show, _ = await sync(db_session, listed)
    await db_session.refresh(show, ["seasons"])
    slots = (
        (show, ArtType.POSTER.server_asset),
        (show.seasons[0], ServerAsset.SEASON_POSTER),
    )
    for owner, kind in slots:
        record_file(owner, kind, FileFacts("0" * 64, 1, 1))

    await sync(db_session, listed, show)
    assert all(local_file(read_asset(owner, kind)) for owner, kind in slots)

    await sync(db_session, replace(listed, folder_path="/shows/New"), show)
    assert not any(local_file(read_asset(owner, kind)) for owner, kind in slots)


@pytest.mark.parametrize(
    ("known", "guids"),
    [
        ({"tmdb_id": 5}, {"tmdb": "5"}),
        ({"tvdb_id": 6}, {"tvdb": "6"}),
        ({"imdb_id": "tt7"}, {"imdb": "tt7"}),
    ],
)
async def test_another_servers_item_of_the_same_id_is_the_title_in_its_folder(
    db_session: AsyncSession, known: dict[str, Any], guids: dict[str, str]
) -> None:
    movie = served_item(
        media_type=MediaType.MOVIE,
        title="Movie",
        folder_path="/movies/Movie",
        server_item_id="m1",
        **known,
    )
    db_session.add(movie)
    await db_session.flush()
    listed = replace(MOVIE, id="other", guids=guids)

    async def found(folder_path: str | None) -> MediaItem | None:
        item = replace(listed, folder_path=folder_path)
        return await module.find_existing_item(db_session, 2, item, ())

    assert await found(None) is movie
    # Other files of the same title keep artwork of their own.
    assert await found("/other/Movie") is None
