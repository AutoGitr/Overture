"""Apply completion-based monitoring policy inside asset write transactions."""

lazy from sqlmodel.ext.asyncio.session import AsyncSession

lazy from overture.db.ledger import item_art_status, read_asset
lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.models.settings import get_app_settings
lazy from overture.db.stored import stored_id
lazy from overture.domain import AssetStatus, AutoUnmonitor, MediaType, ServerAsset
lazy from overture.repositories.seasons import SeasonRepository


async def auto_unmonitor_completed(
    session: AsyncSession,
    item: MediaItem,
    *,
    policy: AutoUnmonitor | None = None,
) -> bool:
    """Unmonitor a completed item; return whether monitoring changed.

    Call after recording assets, before committing and publishing the item.
    Completeness is the assets' stored status, as the library shows it.
    A caller visiting many items passes the *policy* it read once; otherwise
    it is read from the settings here.
    """
    if not item.monitored:
        return False
    if policy is None:
        policy = (await get_app_settings(session)).auto_unmonitor
    if policy is AutoUnmonitor.OFF:
        return False

    theme_complete = read_asset(item, ServerAsset.THEME).status is AssetStatus.COMPLETE
    art_complete = False
    if policy is not AutoUnmonitor.THEME:
        seasons = (
            await SeasonRepository(session).of_items([stored_id(item)], tracked=True)
            if item.media_type == MediaType.SHOW
            else []
        )
        art_complete = (
            item_art_status(item.media_type, item, seasons).art is AssetStatus.COMPLETE
        )

    complete = {
        AutoUnmonitor.ART: art_complete,
        AutoUnmonitor.THEME: theme_complete,
        AutoUnmonitor.ART_OR_THEME: art_complete or theme_complete,
        AutoUnmonitor.ART_AND_THEME: art_complete and theme_complete,
    }[policy]

    if complete:
        item.monitored = False
        session.add(item)
    return complete
