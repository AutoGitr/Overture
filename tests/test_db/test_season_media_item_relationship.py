"""Seasons belong to their media item by a foreign key that deletes them with it."""

lazy from sqlmodel import select, text
lazy from sqlmodel.ext.asyncio.session import AsyncSession

lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.models.season import Season
lazy from overture.domain import MediaType


async def test_deleting_media_item_via_raw_sql_cascades_to_seasons(
    db_session: AsyncSession,
) -> None:
    """The database deletes seasons no session sees go, as after a raw statement."""
    db_session.add(MediaItem(id=1, media_type=MediaType.SHOW, title="Show"))
    await db_session.flush()
    db_session.add_all(Season(media_item_id=1, season_num=num) for num in (1, 2))
    await db_session.flush()

    conn = await db_session.connection()
    await conn.execute(text("DELETE FROM media_items WHERE id = 1"))

    assert (await db_session.exec(select(Season.id))).all() == []
