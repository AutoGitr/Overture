"""Apply completion-based monitoring policy inside asset write transactions."""

lazy from collections.abc import Iterable

lazy from sqlmodel.ext.asyncio.session import AsyncSession

lazy from overture.db.ledger import item_art_status, read_asset
lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.models.season import Season
lazy from overture.db.models.settings import get_app_settings
lazy from overture.db.stored import stored_id
lazy from overture.domain import AssetStatus, AutoUnmonitor, MediaType, ServerAsset
lazy from overture.repositories.seasons import SeasonRepository


def unmonitor_completed(
    item: MediaItem, seasons: Iterable[Season], policy: AutoUnmonitor
) -> bool:
    """Unmonitor a completed item; return whether monitoring changed.

    Completeness is the assets' stored status, as the library shows it;
    *seasons* are the item's tracked seasons.
    """
    if not item.monitored or policy is AutoUnmonitor.OFF:
        return False
    theme = read_asset(item, ServerAsset.THEME).status is AssetStatus.COMPLETE
    art = item_art_status(item.media_type, item, seasons).art is AssetStatus.COMPLETE
    complete = {
        AutoUnmonitor.ART: art,
        AutoUnmonitor.THEME: theme,
        AutoUnmonitor.ART_OR_THEME: art or theme,
        AutoUnmonitor.ART_AND_THEME: art and theme,
    }[policy]
    if complete:
        item.monitored = False
    return complete


async def auto_unmonitor_completed(session: AsyncSession, item: MediaItem) -> bool:
    """Apply the saved policy to an item; return whether monitoring changed.

    Call after recording assets, before committing and publishing the item.
    """
    if not item.monitored:
        return False
    policy = (await get_app_settings(session)).auto_unmonitor
    seasons = (
        await SeasonRepository(session).of_items([stored_id(item)], tracked=True)
        if item.media_type == MediaType.SHOW and policy is not AutoUnmonitor.OFF
        else []
    )
    return unmonitor_completed(item, seasons, policy)
