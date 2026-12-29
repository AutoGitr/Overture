"""One title's catalog entry and the artwork it offers."""

lazy from sqlmodel.ext.asyncio.session import AsyncSession

lazy from overture.catalog_contract.contract import Entry
lazy from overture.db.models.media_item import MediaItem
lazy from overture.domain import ArtType
lazy from overture.repositories.catalog import CatalogRepository
lazy from overture.schemas.art import ArtCandidate
lazy from overture.services.catalog.entries import catalog_title_art
lazy from overture.services.schedules.store import catalog_enabled
lazy from overture.utils.art_urls import art_preview_url, art_source_label


def build_candidate(url: str | None, art_type: ArtType) -> ArtCandidate | None:
    """Build a catalog artwork candidate."""
    if not url:
        return None
    return ArtCandidate(
        url=url,
        preview_url=art_preview_url(url, art_type),
        source=art_source_label(url),
        title="OvertureDB",
        art_type=art_type,
    )


async def find_entry(session: AsyncSession, item: MediaItem) -> Entry | None:
    """Return the entry a stored or unsaved item's IDs name, if any."""
    return (await CatalogRepository(session).match_items([item]))[0]


async def find_own_entry(session: AsyncSession, item: MediaItem) -> Entry | None:
    """Return the entry whose art and theme are the item's own, if any.

    See :meth:`CatalogRepository.own`.
    """
    return (await CatalogRepository(session).own_items([item]))[0]


async def get_art_candidates(
    session: AsyncSession,
    item: MediaItem,
    art_type: ArtType,
    season_num: int | None = None,
) -> list[ArtCandidate]:
    """Return catalog art candidates for one stored or unsaved item.

    Returns an empty list when the catalog is disabled or no entry is found.
    """
    if not await catalog_enabled(session):
        return []
    entry = await find_own_entry(session, item)
    if entry is None:
        return []
    candidate = build_candidate(
        catalog_title_art(entry, art_type, season_num), art_type
    )
    return [candidate] if candidate else []
