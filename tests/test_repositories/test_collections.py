"""Numeric library collection links and membership integrity."""

lazy import pytest
lazy from sqlmodel.ext.asyncio.session import AsyncSession

lazy from overture.db.models.collection_group import CollectionGroup
lazy from overture.db.models.collection_rule import CollectionRule
lazy from overture.db.models.library import Library
lazy from overture.db.models.media_collection import (
    MediaCollection,
    MediaCollectionMember,
)
lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.models.media_server import MediaServer
lazy from overture.domain import FilterField, FilterOperator, MediaType, ServerType
lazy from overture.repositories.collections import CollectionRepository
lazy from overture.utils.time import utc_now
lazy from tests.helpers.collection_fakes import where
lazy from tests.helpers.collection_helpers import server_copy, stored_collection
lazy from tests.helpers.media_servers import served_item


async def test_item_links_choose_the_matching_franchise(
    db_session: AsyncSession,
) -> None:
    db_session.add(
        MediaItem(
            id=1, media_type=MediaType.MOVIE, title="Movie", tmdb_collection_id=10
        )
    )
    db_session.add_all(
        [
            stored_collection(
                id=n,
                server_item_id=f"opaque-{n}",
                media_type=MediaType.MOVIE,
                tmdb_collection_id=tmdb,
            )
            for n, tmdb in [(1, None), (2, 10), (3, 99)]
        ]
    )
    await db_session.flush()
    db_session.add_all(
        MediaCollectionMember(collection_id=n, media_item_id=1) for n in [1, 2, 3]
    )
    await db_session.commit()
    assert await CollectionRepository(db_session).collection_ids_by_item([1]) == {
        1: [2]
    }


async def test_members_held_in_libraries_are_those_with_a_copy_listed_there(
    db_session: AsyncSession,
) -> None:
    kept = served_item(
        id=1, media_type=MediaType.MOVIE, title="Kept", server_item_id="a"
    )
    gone = served_item(
        id=2, media_type=MediaType.MOVIE, title="Gone", server_item_id="b"
    )
    db_session.add_all(
        [
            kept,
            gone,
            stored_collection(
                id=1,
            ),
        ]
    )
    await db_session.flush()
    gone.copies[0].removed_at = utc_now()
    db_session.add_all(
        MediaCollectionMember(collection_id=1, media_item_id=n, position=n)
        for n in [1, 2]
    )
    await db_session.commit()

    assert await CollectionRepository(db_session).member_ids_in(1, ["1:1"]) == [1]


@pytest.fixture
async def two_servers(db_session: AsyncSession) -> CollectionRepository:
    """Collections of the test server, and of a Jellyfin server beside it."""
    db_session.add(
        MediaServer(
            id=2,
            key="second",
            title="Second",
            identity="second",
            server_type=ServerType.JELLYFIN,
        )
    )
    await db_session.flush()
    db_session.add_all(
        Library(
            id=library_id,
            media_type=media_type,
            server_id=server_id,
            title=library_id,
            removed_at=removed_at,
        )
        for library_id, media_type, server_id, removed_at in (
            # The server gave the number of a library that held movies to shows.
            ("1:a", MediaType.MOVIE, 1, utc_now()),
            ("1:a", MediaType.SHOW, 1, None),
            ("1:b", MediaType.MOVIE, 1, None),
            ("2:a", MediaType.MOVIE, 2, None),
            ("2:b", MediaType.MOVIE, 2, None),
        )
    )
    await db_session.commit()
    return CollectionRepository(db_session)


async def test_a_servers_copy_is_told_from_anothers_of_the_same_id(
    two_servers: CollectionRepository,
) -> None:
    session = two_servers.session
    session.add_all(
        [
            stored_collection(id=1, server_item_id="9", library_id="1:a"),
            stored_collection(id=2, server_item_id="9", library_id="2:a"),
            # Still to be made on its server.
            stored_collection(id=3, library_id="1:b"),
        ]
    )
    await session.commit()

    for server_id, collection_id in ((1, 1), (2, 2)):
        found = await two_servers.find_server(server_id, "9")
        assert found is not None
        assert found.id == collection_id
        assert await two_servers.server_copies(server_id) == {"9": collection_id}


async def test_a_server_that_leaves_takes_only_its_own_unmanaged_collections(
    two_servers: CollectionRepository,
) -> None:
    session = two_servers.session
    both = stored_collection(id=3, server_item_id="both", library_id="1:a")
    both.copies.append(server_copy("2:a", "both"))
    managed = stored_collection(id=4, server_item_id="mine", library_id="1:a")
    managed.rule = CollectionRule(collection_id=4)
    # One Overture manages is kept without a library, until it is given one.
    bare = MediaCollection(id=5, title="Bare")
    bare.rule = CollectionRule(collection_id=5)
    session.add_all(
        [
            stored_collection(id=1, server_item_id="gone", library_id="1:a"),
            stored_collection(id=2, server_item_id="stays", library_id="2:a"),
            both,
            managed,
            bare,
        ]
    )
    await session.commit()

    await two_servers.forget_unmanaged_on([1])
    await session.commit()
    session.expire_all()

    rows = await two_servers.list_all()
    assert {row.id: [copy.server_id for copy in row.copies] for row in rows} == {
        2: [2],
        3: [2],
        4: [1],
        5: [],
    }


async def test_collections_and_sets_hold_a_librarys_replacement(
    two_servers: CollectionRepository,
) -> None:
    session = two_servers.session
    chosen = where(FilterField.GENRE, FilterOperator.IS, "Action")
    moved = stored_collection(id=1, title="Moved")
    moved.copies = [server_copy("1:a", "p1", criteria=chosen)]
    # It holds the replacement already, under criteria of its own.
    holds = stored_collection(id=2, title="Holds", library_id="1:b")
    holds.copies.append(server_copy("1:a"))
    shows = stored_collection(
        id=3, title="Shows", library_id="1:a", media_type=MediaType.SHOW
    )
    session.add_all(
        [
            moved,
            holds,
            shows,
            CollectionGroup(
                name="Decades",
                generator={"dimension": "decade", "library_ids": ["1:a", "2:a"]},
            ),
        ]
    )
    await session.commit()

    await two_servers.move_library("1:a", MediaType.MOVIE, "1:b")
    await session.commit()

    rows = {row.title: row for row in await two_servers.list_all()}
    assert {title: row.library_ids for title, row in rows.items()} == {
        "Moved": ["1:b"],
        "Holds": ["1:b"],
        "Shows": ["1:a"],
    }
    assert rows["Moved"].copies[0].server_item_id == "p1"
    assert rows["Moved"].libraries[0].criteria == chosen.model_dump(mode="json")
    [group] = await two_servers.groups()
    assert group.generator == {"dimension": "decade", "library_ids": ["1:b", "2:a"]}


async def test_a_library_moved_to_another_server_joins_the_copy_there(
    two_servers: CollectionRepository,
) -> None:
    session = two_servers.session
    chosen = where(FilterField.GENRE, FilterOperator.IS, "Action")
    row = stored_collection(id=1)
    row.copies = [server_copy("1:a", "p1", criteria=chosen), server_copy("2:a", "j1")]
    session.add(row)
    await session.commit()

    await two_servers.move_library("1:a", MediaType.MOVIE, "2:b")
    await session.commit()

    [row] = await two_servers.list_all()
    # Jellyfin holds every library in one collection.
    [copy] = row.copies
    assert (copy.server_item_id, copy.library_ids) == ("j1", ("2:a", "2:b"))
    assert copy.libraries[1].criteria == chosen.model_dump(mode="json")
