"""Download the selections an item recorded before it had a local folder."""

lazy from overture.db.ledger import read_asset, selection
lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.session import Database
lazy from overture.domain import ITEM_ART_TYPES, ArtType, ServerAsset
lazy from overture.repositories.seasons import SeasonRepository
lazy from overture.services.downloads.queue import JobTarget
lazy from overture.services.downloads.service import DownloadService


async def queue_saved_selection_downloads(
    item_id: int,
    *,
    youtube_id: str | None,
    downloads: DownloadService,
    database: Database,
) -> int:
    """Queue the choices made before adoption, replacing existing local files.

    An item chosen from TMDB records selections only; once sync gives it a
    folder, these downloads fetch what was chosen. The theme ID comes from
    before the local refresh, which may discover an unrelated file's ID.
    Returns how many were queued.
    """
    async with (
        downloads.asset_locks.acquire(item_id),
        database.write_session() as session,
    ):
        item = await session.get(MediaItem, item_id)
        if item is None:
            return 0
        seasons = await SeasonRepository(session).list_tracked_for_item(item_id)
        art = [
            (art_type, saved, None)
            for art_type in ITEM_ART_TYPES
            if (saved := selection(read_asset(item, art_type.server_asset)))
        ] + [
            (ArtType.SEASON_POSTER, saved, season.id)
            for season in seasons
            if (saved := selection(read_asset(season, ServerAsset.SEASON_POSTER)))
        ]
        for art_type, saved, season_id in art:
            await downloads.queue_job(
                session,
                JobTarget.art(
                    item_id,
                    art_type,
                    saved.url,
                    upload_hash=saved.upload_hash,
                    season_id=season_id,
                ),
            )
        theme = (
            youtube_id is not None
            and read_asset(item, ServerAsset.THEME).youtube_id == youtube_id
        )
        if youtube_id is not None and theme:
            await downloads.queue_job(session, JobTarget.theme(item_id, youtube_id))

    await downloads.committed(session)
    return len(art) + theme
