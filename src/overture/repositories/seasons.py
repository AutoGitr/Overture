"""Season query helpers."""

lazy from collections.abc import Collection, Mapping

lazy from sqlmodel import col, or_, select
lazy from sqlmodel.ext.asyncio.session import AsyncSession

lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.models.season import Season
lazy from overture.db.session import id_in
lazy from overture.db.stored import stored_id
lazy from overture.domain import ArtType

#: Seasons whose artwork counts: those with episodes on the server, and every
#: season of an item without a local folder, whose seasons come from TMDB.
TRACKED_SEASON = or_(
    col(Season.episode_count) > 0,
    col(Season.media_item_id).in_(
        select(MediaItem.id).where(col(MediaItem.folder_path).is_(None))
    ),
)


def tracked_seasons(item: MediaItem) -> list[Season]:
    """The :data:`TRACKED_SEASON` ones of an item loaded with its seasons."""
    return [
        season
        for season in item.seasons
        if season.episode_count > 0 or item.folder_path is None
    ]


class SeasonRepository:
    """Centralize recurring season persistence operations."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get_for_item(self, season_id: int, media_item_id: int) -> Season | None:
        """Return a season only when it belongs to the requested media item.

        A season the session already holds is returned without a query.
        """
        season = await self.session.get(Season, season_id)
        return season if season and season.media_item_id == media_item_id else None

    async def art_owner(
        self, item: MediaItem, art_type: ArtType, season_id: int | None
    ) -> MediaItem | Season | None:
        """Return the item, or its season *season_id*, that owns an artwork slot.

        ``None`` means a season-owned slot named no season of this item.
        """
        if not art_type.owned_by_season:
            return item
        if season_id is None:
            return None
        return await self.get_for_item(season_id, stored_id(item))

    async def of_items(
        self, item_ids: Collection[int], *, tracked: bool = False
    ) -> list[Season]:
        """Return the titles' seasons, or only those tracked, by title and number."""
        if not item_ids:
            return []
        stmt = (
            select(Season)
            .where(id_in(Season.media_item_id, item_ids))
            .order_by(col(Season.media_item_id), col(Season.season_num))
        )
        if tracked:
            stmt = stmt.where(TRACKED_SEASON)
        return list((await self.session.exec(stmt)).all())

    async def map_by_number_for_item(self, media_item_id: int) -> dict[int, Season]:
        """Return seasons for one media item keyed by season number."""
        seasons = await self.of_items([media_item_id])
        return {season.season_num: season for season in seasons}

    async def name_seasons(
        self, media_item_id: int, titles: Mapping[int, str | None]
    ) -> None:
        """Give an item the seasons *titles* names by number, keeping its others."""
        seasons = await self.map_by_number_for_item(media_item_id)
        for number, title in titles.items():
            season = seasons.get(number) or Season(
                media_item_id=media_item_id, season_num=number
            )
            season.title = title
            self.session.add(season)
        await self.session.flush()
