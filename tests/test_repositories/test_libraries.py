"""The server's libraries as syncs record them, and what may be filed under them."""

lazy from datetime import UTC, datetime

lazy import pytest
lazy from sqlalchemy.exc import IntegrityError
lazy from sqlmodel import col, delete, select
lazy from sqlmodel.ext.asyncio.session import AsyncSession

lazy from overture.db.models.library import Library
lazy from overture.db.models.media_item import MediaItem
lazy from overture.domain import MediaType
lazy from overture.media_servers.adapters import ServerSection
lazy from overture.repositories.copies import CopyRepository
lazy from overture.repositories.libraries import LibraryRepository, listing_order
lazy from tests.helpers.media_servers import TEST_SERVER_ID, served_item

_FIRST = datetime(2026, 1, 1, tzinfo=UTC)
_LATER = datetime(2026, 2, 1, tzinfo=UTC)


async def _libraries(session: AsyncSession) -> list[tuple[str, str, str, bool]]:
    rows = (await session.exec(select(Library).order_by(col(Library.id)))).all()
    return [
        (row.id, row.media_type, row.title, row.removed_at is not None) for row in rows
    ]


async def test_a_sync_adds_renames_and_marks_libraries_removed(
    db_session: AsyncSession,
) -> None:
    await db_session.exec(delete(Library))
    repo = LibraryRepository(db_session)
    await repo.record(
        TEST_SERVER_ID,
        [
            ServerSection("a", "Films", MediaType.MOVIE, library_id="1:a"),
            ServerSection("b", "Series", MediaType.SHOW, library_id="1:b"),
        ],
        _FIRST,
    )
    await db_session.commit()

    # The next server lists "a" renamed, drops "b" and reuses its key for movies.
    await repo.record(
        TEST_SERVER_ID,
        [
            ServerSection("a", "Movies", MediaType.MOVIE, library_id="1:a"),
            ServerSection("b", "More movies", MediaType.MOVIE, library_id="1:b"),
        ],
        _LATER,
    )
    await db_session.commit()

    assert await _libraries(db_session) == [
        ("1:a", "movie", "Movies", False),
        ("1:b", "movie", "More movies", False),
        ("1:b", "show", "Series", True),
    ]
    assert [library.id for library in await repo.listed(["1:b"])] == ["1:b"]


async def test_a_key_listed_again_with_its_former_type_restores_that_library(
    db_session: AsyncSession,
) -> None:
    await db_session.exec(delete(Library))
    repo = LibraryRepository(db_session)
    for media_type, moment in (
        (MediaType.MOVIE, _FIRST),
        (MediaType.SHOW, _FIRST),
        (MediaType.MOVIE, _LATER),
    ):
        await repo.record(
            TEST_SERVER_ID,
            [ServerSection("b", "B", media_type, library_id="1:b")],
            moment,
        )
        await db_session.commit()

    assert await _libraries(db_session) == [
        ("1:b", "movie", "B", False),
        ("1:b", "show", "B", True),
    ]


async def test_an_item_is_filed_only_under_a_library_of_its_type(
    db_session: AsyncSession,
) -> None:
    await db_session.exec(delete(Library))
    await LibraryRepository(db_session).record(
        TEST_SERVER_ID,
        [ServerSection("films", "Films", MediaType.MOVIE, library_id="1:films")],
        _FIRST,
    )
    await db_session.commit()
    db_session.add(
        served_item(
            media_type=MediaType.SHOW,
            title="Show",
            server_item_id="show",
            library_id="1:films",
        )
    )
    with pytest.raises(IntegrityError):
        await db_session.commit()


async def test_a_title_in_a_removed_library_is_hidden_when_its_key_returns_as_shows(
    db_session: AsyncSession,
) -> None:
    await db_session.exec(delete(Library))
    repo = LibraryRepository(db_session)
    films = [ServerSection("b", "B", MediaType.MOVIE, library_id="1:b")]
    await repo.record(TEST_SERVER_ID, films, _FIRST)
    movie = served_item(
        media_type=MediaType.MOVIE,
        title="Film",
        server_item_id="film",
        library_id="1:b",
    )
    db_session.add(movie)
    await db_session.commit()
    shows = [ServerSection("b", "B", MediaType.SHOW, library_id="1:b")]
    await repo.record(TEST_SERVER_ID, shows, _LATER)

    await CopyRepository(db_session).refresh_presence([TEST_SERVER_ID], _LATER)
    await db_session.commit()

    hidden = await db_session.get(MediaItem, movie.id)
    assert hidden is not None
    assert hidden.server_removed_at is not None


def test_libraries_are_listed_movies_first_then_by_server_then_by_title() -> None:
    listed = [
        Library(id=library_id, media_type=media_type, server_id=server_id, title=title)
        for library_id, media_type, server_id, title in (
            ("2:a", MediaType.MOVIE, 2, "Films"),
            ("2:b", MediaType.SHOW, 2, "A show"),
            # A server that left MEDIA_SERVERS comes after those in it.
            ("3:a", MediaType.MOVIE, 3, "Away"),
            ("1:c", MediaType.MOVIE, 1, "Movies"),
            ("1:b", MediaType.MOVIE, 1, "Movies"),
            ("1:a", MediaType.MOVIE, 1, "Zombies"),
        )
    ]

    # MEDIA_SERVERS names the second server first.
    listed.sort(key=lambda library: listing_order(library, [2, 1]))

    assert [library.id for library in listed] == [
        "2:a",
        "1:b",
        "1:c",
        "1:a",
        "3:a",
        "2:b",
    ]
