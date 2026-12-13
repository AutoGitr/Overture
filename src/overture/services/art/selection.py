"""Resolve artwork targets and adopt a local file's identical source.

Adopting records which public URL a local file came from without touching the
file. It is only done for bytes verified identical, and only while the file is
still the one that was verified.
"""

lazy from dataclasses import dataclass

lazy from sqlmodel.ext.asyncio.session import AsyncSession

lazy from overture.db.ledger import (
    FileFacts,
    Selection,
    local_file,
    read_asset,
    record_content,
    select_art,
    selection,
)
lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.models.season import Season
lazy from overture.db.session import Database
lazy from overture.domain import ArtType
lazy from overture.repositories.seasons import SeasonRepository
lazy from overture.services.library.completion import auto_unmonitor_completed
lazy from overture.services.storage import media_files
lazy from overture.services.storage.assets import AssetStorage
lazy from overture.utils.art_urls import PublicArtUrl
lazy from overture.utils.threads import owned_thread


@dataclass(slots=True, frozen=True)
class ArtTarget:
    """An item and the owner of one of its art slots: itself or a season."""

    item: MediaItem
    owner: MediaItem | Season

    @property
    def season(self) -> Season | None:
        """The season owning the slot, if a season does."""
        return self.owner if isinstance(self.owner, Season) else None


async def resolve_art_target(
    session: AsyncSession,
    item_id: int,
    art_type: ArtType,
    season_id: int | None,
) -> ArtTarget | None:
    """Load the item and the slot's owner, if the slot exists for the item."""
    item = await session.get(MediaItem, item_id)
    if not item:
        return None
    owner = await SeasonRepository(session).art_owner(item, art_type, season_id)
    if owner is None:
        return None
    return ArtTarget(item, owner)


async def adopt_art(
    item_id: int,
    art_type: ArtType,
    *,
    season_id: int | None,
    url: PublicArtUrl,
    verified: FileFacts,
    planned: Selection | None,
    asset_storage: AssetStorage,
    database: Database,
) -> bool:
    """Record *url* as the selection of the identical local file *verified*.

    *planned* is the selection the slot held when the file was compared.

    Returns:
        Whether it was recorded; ``False`` when the file, its record or the
        slot's selection changed after verification.
    """
    async with asset_storage.asset_locks.acquire(item_id):
        async with database.read_session() as session:
            target = await resolve_art_target(session, item_id, art_type, season_id)
        if target is None:
            return False
        path = await owned_thread(
            asset_storage.find_local_art_path,
            art_type,
            item=target.item,
            season=target.season,
        )
        stored = (
            None if path is None else await owned_thread(media_files.stored_file, path)
        )
        if stored is None or (stored.file_hash, stored.mtime_ns, stored.size) != (
            verified.file_hash,
            verified.file_mtime_ns,
            verified.file_size,
        ):
            return False
        async with database.write_session() as session:
            target = await resolve_art_target(session, item_id, art_type, season_id)
            if target is None:
                return False
            item, owner = target.item, target.owner
            kind = art_type.server_asset
            asset = read_asset(owner, kind)
            # A selection saved meanwhile is the user's, not the run's to replace.
            if local_file(asset) != verified or selection(asset) != planned:
                return False
            select_art(owner, kind, url)
            # The file's bytes are the link's, so it is the selection's content.
            record_content(owner, kind, verified.content())
            session.add(owner)
            await auto_unmonitor_completed(session, item)
    return True
