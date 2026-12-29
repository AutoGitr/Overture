"""Download the selections an item recorded before it had a local folder."""

lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.session import Database
lazy from overture.domain import ServerAsset
lazy from overture.repositories.seasons import SeasonRepository
lazy from overture.services.downloads.queue import DownloadQueue
lazy from overture.services.downloads.targets import title_targets


async def queue_saved_selection_downloads(
    item_id: int,
    *,
    youtube_id: str | None,
    downloads: DownloadQueue,
    database: Database,
) -> bool:
    """Queue the choices made before adoption, replacing existing local files.

    An item chosen from TMDB records selections only; once sync gives it a
    folder, these downloads fetch what was chosen. The theme ID comes from
    before the local refresh, which may discover an unrelated file's ID. The
    caller holds the item's asset lock, as sync does for each item.
    Returns whether there was anything to queue.
    """
    async with database.write_session() as session:
        item = await session.get(MediaItem, item_id)
        if item is None:
            return False
        seasons = await SeasonRepository(session).of_items([item_id], tracked=True)
        selected = [
            download
            for target in title_targets([item], seasons, list(ServerAsset))
            if (download := target.selected_download())
            and (target.kind is not ServerAsset.THEME or download.source == youtube_id)
        ]
        for download in selected:
            downloads.queue_job(session, download, item.title)
    return bool(selected)
