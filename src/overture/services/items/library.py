"""Shared media-item serialization and library websocket events."""

lazy from collections import defaultdict
lazy from collections.abc import Collection, Mapping, Sequence
lazy from itertools import batched

lazy from sqlmodel import col, select
lazy from sqlmodel.ext.asyncio.session import AsyncSession

lazy from overture.catalog_contract.contract import IDENTITY_FIELDS, entry_file_stem
lazy from overture.db.ledger import HoldsAssets, dimensions, read_asset
lazy from overture.db.models.catalog import CatalogItem
lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.models.season import Season
lazy from overture.db.models.settings import get_app_settings
lazy from overture.db.session import CHUNK_SIZE, Database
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
    LibraryChangeSource,
    MediaItemRead,
    MediaItemSummary,
)
lazy from overture.services.catalog.agreement import item_agreement
lazy from overture.services.items.reads import (
    ItemFacts,
    media_item_read_from_model,
    media_item_summary_from_model,
)
lazy from overture.utils.errors import NotFoundError
lazy from overture.utils.image import has_incorrect_aspect_ratio
lazy from overture.ws.events import EventPublisher


def _catalog_complete(item: CatalogItem, *, trust_no_theme: bool) -> bool:
    # A title flagged as having no theme lacks no theme, when the user trusts the flag.
    themed = item.youtube_id_overturedb or (trust_no_theme and item.no_theme)
    return bool(item.poster_url and item.background_url and themed)


def _catalog_status_item_ids(
    items: Sequence[MediaItem],
    public_items: dict[int, CatalogItem],
    seasons_by_item: Mapping[int, Sequence[Season]],
    public_seasons_by_item_id: dict[int, dict[int, str]],
    *,
    trust_no_theme: bool,
) -> tuple[set[int], set[int]]:
    themerrdb_item_ids = {
        item.id
        for item in items
        if item.id is not None
        and (public_item := public_items.get(item.id)) is not None
        and bool(public_item.youtube_id_themerrdb)
    }

    complete_item_ids: set[int] = set()
    for item in items:
        item_id = stored_id(item)
        public_item = public_items.get(item_id)
        if not public_item or not _catalog_complete(
            public_item, trust_no_theme=trust_no_theme
        ):
            continue
        if item.media_type == MediaType.SHOW:
            required_seasons = {s.season_num for s in seasons_by_item.get(item_id, ())}
            public_seasons = public_seasons_by_item_id.get(public_item.id or -1, {})
            if not required_seasons or not required_seasons.issubset(public_seasons):
                continue
        complete_item_ids.add(item_id)
    return complete_item_ids, themerrdb_item_ids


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


def _by_item_id(
    items: Sequence[MediaItem], entries: Sequence[CatalogItem | None]
) -> dict[int, CatalogItem]:
    """Key each stored item's entry, of *entries* in item order, by the item's ID."""
    return {
        item.id: entry
        for item, entry in zip(items, entries, strict=True)
        if item.id is not None and entry is not None
    }


async def _item_facts(
    db: AsyncSession, items: Sequence[MediaItem], assets: Mapping[int, HoldsAssets]
) -> list[tuple[MediaItem, ItemFacts]]:
    """Load, in bulk, what each item's response reads beyond its own row.

    *assets* holds each item's own assets, by item.
    """
    if not items:
        return []

    settings_row = await get_app_settings(db)
    tolerance = settings_row.aspect_ratio_tolerance
    ids = {
        media_type: [
            item.id
            for item in items
            if item.id is not None and item.media_type is media_type
        ]
        for media_type in MediaType
    }
    item_ids = [*ids[MediaType.MOVIE], *ids[MediaType.SHOW]]
    movie_ids = ids[MediaType.MOVIE]
    seasons_by_item: defaultdict[int, list[Season]] = defaultdict(list)
    if ids[MediaType.SHOW]:
        for season in await SeasonRepository(db).list_tracked_for_items(
            ids[MediaType.SHOW]
        ):
            seasons_by_item[season.media_item_id].append(season)
    catalog = CatalogRepository(db)
    matched = await catalog.match_items(items)
    # The entry an ID matched shows whether the IDs agree; only the title's own
    # entry says what OvertureDB holds for it.
    public_items = _by_item_id(items, matched)
    own_items = _by_item_id(items, CatalogRepository.own(items, matched))
    season_posters = await catalog.season_posters_by_item_ids(
        {
            public_item.id
            for public_item in own_items.values()
            if public_item.id is not None and public_item.media_type == MediaType.SHOW
        }
    )
    complete_item_ids, themerrdb_item_ids = _catalog_status_item_ids(
        items,
        own_items,
        seasons_by_item,
        season_posters,
        trust_no_theme=settings_row.overturedb_no_theme,
    )
    copies = await CopyRepository(db).listed_copies(item_ids)
    collections = await CollectionRepository(db).collection_ids_by_item(item_ids)
    directors = (
        await TermRepository(db).values_by_item(movie_ids, TermKind.DIRECTOR)
        if movie_ids
        else {}
    )
    facts: list[tuple[MediaItem, ItemFacts]] = []
    for item in items:
        item_id = stored_id(item)
        seasons = seasons_by_item[item_id]
        own_assets = assets[item_id]
        public_item = public_items.get(item_id)
        own_item = own_items.get(item_id)
        facts.append(
            (
                item,
                ItemFacts(
                    assets=own_assets,
                    catalog_ids=CatalogRepository.ids_agreement(item, public_item),
                    catalog_selections=item_agreement(
                        item.media_type,
                        own_assets,
                        own_item,
                        seasons,
                        season_posters.get(stored_id(own_item), {}) if own_item else {},
                    ),
                    catalog_complete=item.id in complete_item_ids,
                    catalog_themerrdb=item.id in themerrdb_item_ids,
                    library_collection_id=next(
                        iter(collections.get(item_id, [])), None
                    ),
                    copies=copies.get(item_id, ()),
                    seasons=seasons,
                    directors=directors.get(item_id, ()),
                    has_incorrect_aspect_ratio=_has_incorrect_aspect_ratio(
                        own_assets, seasons, tolerance
                    ),
                    catalog_entry_key=entry_file_stem(
                        own_item.model_dump(include=set(IDENTITY_FIELDS))
                    )
                    if own_item
                    else None,
                ),
            )
        )
    return facts


async def media_item_reads_with_catalog_status(
    db: AsyncSession, items: Sequence[MediaItem]
) -> list[MediaItemRead]:
    """Return the items as the library API shows one."""
    held = {item.id: item for item in items if item.id is not None}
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
    assets = await AssetRepository(db).of_items(
        [item.id for item in items if item.id is not None]
    )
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
    source: LibraryChangeSource,
    publisher: EventPublisher,
    *,
    database: Database,
) -> MediaItemRead | None:
    """Broadcast the item as stored, or its removal once hidden.

    Returns:
        The broadcast item, or ``None`` when it is gone or hidden.
    """
    reads = await emit_library_items_upserted(
        [item_id], source, publisher, database=database
    )
    return reads[0] if reads else None


async def emit_library_items_upserted(
    item_ids: Collection[int],
    source: LibraryChangeSource,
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
        items: list[MediaItem] = []
        for batch in batched(item_ids, CHUNK_SIZE, strict=False):
            items.extend(
                (
                    await db.exec(select(MediaItem).where(col(MediaItem.id).in_(batch)))
                ).all()
            )
        removed = [item for item in items if item.server_removed_at is not None]
        reads = await media_item_reads_with_catalog_status(
            db, [item for item in items if item.server_removed_at is None]
        )

    for item in removed:
        if item.id is not None:
            await emit_library_item_removed(item.id, item.media_type, source, publisher)
    for read in reads:
        await publisher.broadcast(
            "library.item.upserted",
            {"item": read.model_dump(mode="json"), "source": source},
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


async def emit_library_item_removed(
    media_item_id: int,
    media_type: MediaType,
    source: LibraryChangeSource,
    publisher: EventPublisher,
) -> None:
    """Broadcast removal from the visible library/sidebar."""
    await publisher.broadcast(
        "library.item.removed",
        {
            "media_item_id": media_item_id,
            "media_type": media_type,
            "source": source,
        },
    )
