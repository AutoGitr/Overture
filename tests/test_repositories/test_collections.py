"""Numeric library collection links and membership integrity."""

lazy from sqlmodel.ext.asyncio.session import AsyncSession

lazy from overture.db.models.media_collection import (
    MediaCollectionMember,
)
lazy from overture.db.models.media_item import MediaItem
lazy from overture.domain import MediaType
lazy from overture.repositories.collections import CollectionRepository
lazy from overture.utils.time import utc_now
lazy from tests.helpers.collection_helpers import stored_collection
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
