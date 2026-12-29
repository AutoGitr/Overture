"""Shared media-item serialization and library websocket events."""

lazy from collections import defaultdict
lazy from collections.abc import Collection, Mapping, Sequence

lazy from sqlmodel import select
lazy from sqlmodel.ext.asyncio.session import AsyncSession

lazy from overture.catalog_contract.contract import Entry
lazy from overture.db.ledger import HoldsAssets, dimensions, read_asset
lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.models.season import Season
lazy from overture.db.models.settings import AppSettings, get_app_settings
lazy from overture.db.session import Database, id_in
lazy from overture.db.stored import stored_id
lazy from overture.domain import ArtType, AspectRatioTolerance, MediaType, TermKind
lazy from overture.repositories.assets import AssetRepository
lazy from overture.repositories.catalog import CatalogRepository
lazy from overture.repositories.collections import CollectionRepository
lazy from overture.repositories.copies import CopyRepository
lazy from overture.repositories.media_items import MediaItemRepository
lazy from overture.repositories.seasons import SeasonRepository
lazy from overture.repositories.terms import TermRepository
lazy from overture.schemas.library import (
    MediaItemRead,
    MediaItemSummary,
)
lazy from overture.services.catalog.agreement import item_agreement
lazy from overture.services.catalog.entries import season_posters, settles_theme
lazy from overture.services.items.reads import (
    ItemFacts,
    media_item_read_from_model,
    media_item_summary_from_model,
)
lazy from overture.utils.errors import NotFoundError
lazy from overture.utils.image import has_incorrect_aspect_ratio
lazy from overture.ws.events import EventPublisher


def _catalog_complete(
    item: MediaItem,
    entry: Entry | None,
    seasons: Sequence[Season],
    settings: AppSettings,
) -> bool:
    """Whether a title's entry holds everything it needs, every season included."""
    if (
        entry is None
        or not (entry.get("poster_url") and entry["background_url"])
        or not settles_theme(entry, settings)
    ):
        return False
    required = {season.season_num for season in seasons}
    return item.media_type is MediaType.MOVIE or bool(
        required and required <= season_posters(entry).keys()
    )


def _has_incorrect_aspect_ratio(
    item: HoldsAssets, seasons: list[Season], tolerance: AspectRatioTolerance
) -> bool:
    """Return whether the item's poster, background or a season poster is misshapen."""
    owners: list[tuple[HoldsAssets, ArtType]] = [
        (item, ArtType.POSTER),
        (item, ArtType.BACKGROUND),
        *((season, ArtType.SEASON_POSTER) for season in seasons),
    ]
    return any(
        has_incorrect_aspect_ratio(
            *dimensions(read_asset(owner, art_type.server_asset)), art_type, tolerance
        )
        for owner, art_type in owners
    )


async def _item_facts(
    db: AsyncSession, items: Sequence[MediaItem], assets: Mapping[int, HoldsAssets]
) -> list[tuple[MediaItem, ItemFacts]]:
    """Load, in bulk, what each item's response reads beyond its own row.

    *assets* holds each item's own assets, by item.
    """
    if not items:
        return []

    settings = await get_app_settings(db)
    item_ids = [stored_id(item) for item in items]
    seasons_by_item: defaultdict[int, list[Season]] = defaultdict(list)
    for season in await SeasonRepository(db).of_items(
        [stored_id(item) for item in items if item.media_type is MediaType.SHOW],
        tracked=True,
    ):
        seasons_by_item[season.media_item_id].append(season)
    # The entry an ID matched shows whether the IDs agree; only the title's own
    # entry says what OvertureDB holds for it.
    matched = await CatalogRepository(db).match_items(items)
    own = CatalogRepository.own(items, matched)
    copies = await CopyRepository(db).listed_copies(item_ids)
    collections = await CollectionRepository(db).collection_ids_by_item(item_ids)
    directors = await TermRepository(db).held(item_ids, [TermKind.DIRECTOR])
    facts: list[tuple[MediaItem, ItemFacts]] = []
    for item_id, item, match, entry in zip(item_ids, items, matched, own, strict=True):
        seasons = seasons_by_item[item_id]
        facts.append(
            (
                item,
                ItemFacts(
                    assets=assets[item_id],
                    catalog_ids=CatalogRepository.ids_agreement(item, match),
                    catalog_selections=item_agreement(
                        item.media_type, assets[item_id], entry, seasons
                    ),
                    catalog_complete=_catalog_complete(item, entry, seasons, settings),
                    library_collection_id=next(
                        iter(collections.get(item_id, [])), None
                    ),
                    copies=copies.get(item_id, ()),
                    seasons=seasons,
                    directors=directors.get(item_id, {}).get(TermKind.DIRECTOR, ()),
                    has_incorrect_aspect_ratio=_has_incorrect_aspect_ratio(
                        assets[item_id], seasons, settings.aspect_ratio_tolerance
                    ),
                    catalog_entry=entry,
                ),
            )
        )
    return facts


async def media_item_reads_with_catalog_status(
    db: AsyncSession, items: Sequence[MediaItem]
) -> list[MediaItemRead]:
    """Return the items as the library API shows one."""
    held = {stored_id(item): item for item in items}
    return [
        media_item_read_from_model(item, facts)
        for item, facts in await _item_facts(db, items, held)
    ]


async def list_library_summaries(
    db: AsyncSession, media_type: MediaType | None = None
) -> list[MediaItemSummary]:
    """Return the visible library, optionally of one type, as list views."""
    items = await MediaItemRepository(db).list_visible(media_type)
    # Read as columns: as ORM objects, a large library's assets and their
    # deliveries cost more to build than everything else in the list.
    assets = await AssetRepository(db).of_items([stored_id(item) for item in items])
    return [
        media_item_summary_from_model(item, facts)
        for item, facts in await _item_facts(db, items, assets)
    ]


async def require_item(db: AsyncSession, item_id: int) -> MediaItem:
    """Return the media item, or raise the public 404 every caller wants."""
    item = await db.get(MediaItem, item_id)
    if not item:
        raise NotFoundError("Item not found")
    return item


async def emit_library_item_upserted(
    item_id: int,
    publisher: EventPublisher,
    *,
    database: Database,
) -> MediaItemRead | None:
    """Broadcast the item as stored, or its removal once hidden.

    Returns:
        The broadcast item, or ``None`` when it is gone or hidden.
    """
    reads = await emit_library_items_upserted([item_id], publisher, database=database)
    return reads[0] if reads else None


async def emit_library_items_upserted(
    item_ids: Collection[int],
    publisher: EventPublisher,
    *,
    database: Database,
) -> list[MediaItemRead]:
    """Broadcast each item as stored, or its removal once hidden.

    The items are read afresh and together, so an event never carries a row a
    closed transaction left behind, and a batch costs the queries of one item.

    Returns:
        The broadcast items, without the removed ones.
    """
    if not item_ids:
        return []
    async with database.read_session() as db:
        items = (
            await db.exec(select(MediaItem).where(id_in(MediaItem.id, item_ids)))
        ).all()
        removed = [
            stored_id(item) for item in items if item.server_removed_at is not None
        ]
        reads = await media_item_reads_with_catalog_status(
            db, [item for item in items if item.server_removed_at is None]
        )

    if removed:
        publisher.publish("library.items.removed", {"item_ids": removed})
    for read in reads:
        publisher.publish(
            "library.item.upserted",
            {"item": read.model_dump(mode="json")},
        )
    return reads


async def library_item_read(item_id: int, *, database: Database) -> MediaItemRead:
    """Return the item as the library API shows it.

    Raises:
        OvertureError: When the item does not exist.
    """
    async with database.read_session() as db:
        (read,) = await media_item_reads_with_catalog_status(
            db, [await require_item(db, item_id)]
        )
    return read
