"""Shared media-item serialization and library websocket events."""

lazy from collections import defaultdict
lazy from collections.abc import Collection, Mapping, Sequence
lazy from itertools import batched

lazy from sqlmodel import col, select
lazy from sqlmodel.ext.asyncio.session import AsyncSession

lazy from ... import protocols
lazy from ...catalog_contract.contract import IDENTITY_FIELDS, entry_file_stem
lazy from ...db.ledger import combined_status, dimensions, read_asset
lazy from ...db.models.catalog import CatalogItem
lazy from ...db.models.media_item import MediaItem
lazy from ...db.models.season import Season
lazy from ...db.models.settings import get_app_settings
lazy from ...db.session import CHUNK_SIZE, Database
lazy from ...domain import (
    ArtSource,
    ArtType,
    AspectRatioTolerance,
    AssetStatus,
    MediaType,
    MetadataIssue,
    ServerAsset,
    TermKind,
)
lazy from ...repositories.catalog import CatalogRepository, ExternalIdentity
lazy from ...repositories.collections import CollectionRepository
lazy from ...repositories.copies import CopyRepository
lazy from ...repositories.media_items import (
    MediaItemRepository,
    SummaryAssetRow,
    VisibleItemRow,
)
lazy from ...repositories.seasons import SeasonRepository
lazy from ...repositories.terms import TermRepository
lazy from ...schemas.assets import (
    ArtAssetSummary,
    ThemeAssetSummary,
    TitleAssetsSummary,
)
lazy from ...schemas.library import (
    MediaItemRead,
    MediaItemSummary,
    media_item_read_from_model,
)
lazy from ...utils.art_urls import art_preview_url, selected_art_source
lazy from ...utils.errors import PublicServiceError
lazy from ...utils.image import has_incorrect_aspect_ratio
lazy from ..catalog.agreement import item_agreement, summary_agreement


def _catalog_complete(item: CatalogItem, *, trust_no_theme: bool) -> bool:
    # A title flagged as having no theme lacks no theme, when the user trusts the flag.
    themed = item.youtube_id_overturedb or (trust_no_theme and item.no_theme)
    return bool(item.poster_url and item.background_url and themed)


def _catalog_status_item_ids(
    items: Sequence[ExternalIdentity],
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
        if item.id is None:
            continue
        public_item = public_items.get(item.id)
        if not public_item or not _catalog_complete(
            public_item, trust_no_theme=trust_no_theme
        ):
            continue
        if item.media_type == MediaType.SHOW:
            required_seasons = {s.season_num for s in seasons_by_item.get(item.id, ())}
            public_seasons = public_seasons_by_item_id.get(public_item.id or -1, {})
            if not required_seasons or not required_seasons.issubset(public_seasons):
                continue
        complete_item_ids.add(item.id)
    return complete_item_ids, themerrdb_item_ids


def _has_incorrect_aspect_ratio(
    item: MediaItem, seasons: list[Season], tolerance: AspectRatioTolerance
) -> bool:
    """Return whether the item's poster, background or a season poster is misshapen."""
    owners: list[tuple[MediaItem | Season, ArtType]] = [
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


async def _load_catalog_context(
    db: AsyncSession,
    items: Sequence[ExternalIdentity],
    seasons_by_item: Mapping[int, list[Season]],
    *,
    trust_no_theme: bool,
) -> tuple[
    dict[int, CatalogItem],
    dict[int, dict[int, str]],
    set[int],
    set[int],
]:
    catalog = CatalogRepository(db)
    public_items = await catalog.items_by_media_item_id(items)
    season_posters = await catalog.season_posters_by_item_ids(
        {
            public_item.id
            for public_item in public_items.values()
            if public_item.id is not None and public_item.media_type == MediaType.SHOW
        }
    )
    complete_ids, themerrdb_ids = _catalog_status_item_ids(
        items,
        public_items,
        seasons_by_item,
        season_posters,
        trust_no_theme=trust_no_theme,
    )
    return public_items, season_posters, complete_ids, themerrdb_ids


async def _seasons_by_show_id(
    db: AsyncSession, items: Sequence[ExternalIdentity]
) -> defaultdict[int, list[Season]]:
    show_ids = [
        item.id
        for item in items
        if item.media_type == MediaType.SHOW and item.id is not None
    ]
    seasons_by_item: defaultdict[int, list[Season]] = defaultdict(list)
    if show_ids:
        for season in await SeasonRepository(db).list_tracked_for_items(show_ids):
            seasons_by_item[season.media_item_id].append(season)
    return seasons_by_item


async def media_item_reads_with_catalog_status(
    db: AsyncSession,
    items: Sequence[MediaItem],
) -> list[MediaItemRead]:
    """Serialize media items using the nested asset shape returned
    by the library API."""
    if not items:
        return []

    settings_row = await get_app_settings(db)
    tolerance = settings_row.aspect_ratio_tolerance
    seasons_by_item = await _seasons_by_show_id(db, items)
    (
        public_items,
        season_posters,
        complete_item_ids,
        themerrdb_item_ids,
    ) = await _load_catalog_context(
        db, items, seasons_by_item, trust_no_theme=settings_row.overturedb_no_theme
    )

    item_ids = [item.id for item in items if item.id is not None]
    movie_ids = [
        item.id
        for item in items
        if item.id is not None and item.media_type == MediaType.MOVIE
    ]
    copies = await CopyRepository(db).listed_copies(item_ids)
    collections = await CollectionRepository(db).collection_ids_by_item(item_ids)
    directors = (
        await TermRepository(db).values_by_item(movie_ids, TermKind.DIRECTOR)
        if movie_ids
        else {}
    )
    reads: list[MediaItemRead] = []
    for item in items:
        if item.id is None:
            continue

        seasons = seasons_by_item[item.id]
        public_item = public_items.get(item.id)
        reads.append(
            media_item_read_from_model(
                item,
                catalog_ids=CatalogRepository.ids_agreement(item, public_item),
                catalog_selections=item_agreement(
                    item,
                    public_item,
                    seasons,
                    season_posters.get(public_item.id or 0, {}) if public_item else {},
                ),
                catalog_complete=item.id in complete_item_ids,
                catalog_themerrdb=item.id in themerrdb_item_ids,
                library_collection_id=next(iter(collections.get(item.id, [])), None),
                copies=copies.get(item.id, ()),
                seasons=seasons,
                directors=directors.get(item.id, ()),
                has_incorrect_aspect_ratio=_has_incorrect_aspect_ratio(
                    item, seasons, tolerance
                ),
                catalog_entry_key=entry_file_stem(
                    public_item.model_dump(include=set(IDENTITY_FIELDS))
                )
                if public_item
                else None,
            )
        )

    return reads


def _summary_art_source(asset: SummaryAssetRow | None) -> ArtSource | None:
    if asset is None:
        return None
    if asset.generated_style:
        return ArtSource.GENERATED
    return ArtSource.UPLOAD if asset.upload_hash else selected_art_source(asset.url)


def _summary_dimensions(asset: SummaryAssetRow | None) -> tuple[int | None, int | None]:
    if asset is None:
        return None, None
    return (
        (asset.file_width, asset.file_height)
        if asset.file_hash is not None
        else (asset.width, asset.height)
    )


def _art_asset_summary(
    asset: SummaryAssetRow | None, art_type: ArtType, *, has_folder: bool
) -> ArtAssetSummary:
    if asset is None:
        return ArtAssetSummary(status=AssetStatus.MISSING)
    width, height = _summary_dimensions(asset)
    # Items with a local folder show either their local file or server art.
    show_remote = not has_folder and asset.file_hash is None
    return ArtAssetSummary(
        status=asset.status,
        source=_summary_art_source(asset),
        width=width,
        height=height,
        file_hash=asset.file_hash,
        url=asset.url if show_remote else None,
        preview_url=art_preview_url(asset.url, art_type)
        if show_remote and asset.url
        else None,
    )


def _theme_asset_summary(asset: SummaryAssetRow | None) -> ThemeAssetSummary:
    if asset is None:
        return ThemeAssetSummary(status=AssetStatus.MISSING)
    return ThemeAssetSummary(
        status=asset.status,
        youtube_id=asset.youtube_id,
        youtube_id_source=asset.youtube_id_source,
        youtube_title=asset.youtube_title,
        duration=asset.duration or asset.file_duration or asset.youtube_duration,
    )


def _summary_issues(
    row: VisibleItemRow,
    catalog_ids: str | None,
    *,
    has_copies: bool,
) -> list[MetadataIssue]:
    found = {
        MetadataIssue.NO_TMDB_ID: not row.tmdb_id,
        MetadataIssue.NO_TVDB_ID: row.media_type is MediaType.SHOW and not row.tvdb_id,
        MetadataIssue.NO_IMDB_ID: not row.imdb_id,
        MetadataIssue.NO_LOCAL_PATH: not row.folder_path,
        MetadataIssue.NO_YEAR: not row.year,
        MetadataIssue.NO_SERVER_ID: not has_copies,
        MetadataIssue.ID_MISMATCH: catalog_ids == "mismatching",
    }
    return [issue for issue in MetadataIssue if found[issue]]


async def list_library_summaries(
    db: AsyncSession, media_type: MediaType | None = None
) -> list[MediaItemSummary]:
    """Return compact library summaries from projected column queries."""
    repo = MediaItemRepository(db)
    rows = await repo.list_visible_rows(media_type)
    if not rows:
        return []

    settings_row = await get_app_settings(db)
    tolerance = settings_row.aspect_ratio_tolerance
    seasons_by_item = await _seasons_by_show_id(db, rows)
    (
        public_items,
        season_posters,
        complete_ids,
        themerrdb_ids,
    ) = await _load_catalog_context(
        db, rows, seasons_by_item, trust_no_theme=settings_row.overturedb_no_theme
    )
    item_ids = [row.id for row in rows]
    movie_ids = [row.id for row in rows if row.media_type == MediaType.MOVIE]
    assets_by_item = await repo.item_asset_summaries(item_ids)
    copies_by_item = await CopyRepository(db).listed_copy_summaries(item_ids)
    directors = (
        await TermRepository(db).values_by_item(movie_ids, TermKind.DIRECTOR)
        if movie_ids
        else {}
    )

    summaries: list[MediaItemSummary] = []
    for row in rows:
        seasons = seasons_by_item[row.id]
        public_item = public_items.get(row.id)
        item_assets = assets_by_item.get(row.id, {})
        poster = item_assets.get(ServerAsset.POSTER)
        background = item_assets.get(ServerAsset.BACKGROUND)
        theme = item_assets.get(ServerAsset.THEME)

        season_posters_list = [
            read_asset(season, ServerAsset.SEASON_POSTER) for season in seasons
        ]
        season_posters_status = combined_status(a.status for a in season_posters_list)
        art_parts = [
            poster.status if poster else AssetStatus.MISSING,
            background.status if background else AssetStatus.MISSING,
        ]
        if row.media_type is MediaType.SHOW:
            art_parts.append(season_posters_status)
        art_status = combined_status(art_parts)

        sources = {
            ArtSource.GENERATED
            if a.generated_style
            else (ArtSource.UPLOAD if a.upload_hash else selected_art_source(a.url))
            for a in season_posters_list
        }
        season_widths = [dimensions(a)[0] for a in season_posters_list]
        bad_aspect = any(
            has_incorrect_aspect_ratio(*_summary_dimensions(asset), art_type, tolerance)
            for asset, art_type in (
                (poster, ArtType.POSTER),
                (background, ArtType.BACKGROUND),
            )
        ) or any(
            has_incorrect_aspect_ratio(
                *dimensions(asset), ArtType.SEASON_POSTER, tolerance
            )
            for asset in season_posters_list
        )

        item_copies = copies_by_item.get(row.id, ())
        lead = next(iter(item_copies), None)
        catalog_ids = CatalogRepository.ids_agreement(row, public_item)
        summaries.append(
            MediaItemSummary(
                id=row.id,
                media_type=row.media_type,
                title=row.title,
                sort_title=row.sort_title,
                year=row.year,
                tmdb_id=row.tmdb_id,
                tvdb_id=row.tvdb_id,
                imdb_id=row.imdb_id,
                has_folder=bool(row.folder_path),
                library_ids=list(dict.fromkeys(c[0] for c in item_copies)),
                monitored=row.monitored,
                directors=list(directors.get(row.id, ())),
                studio=row.studio,
                assets=TitleAssetsSummary(
                    poster=_art_asset_summary(
                        poster, ArtType.POSTER, has_folder=bool(row.folder_path)
                    ),
                    background=_art_asset_summary(
                        background, ArtType.BACKGROUND, has_folder=bool(row.folder_path)
                    ),
                    theme=_theme_asset_summary(theme),
                ),
                art_status=art_status,
                season_posters_status=season_posters_status,
                server_poster_version=lead[1] if lead else None,
                server_background_version=lead[2] if lead else None,
                season_posters_sources=[
                    source for source in ArtSource if source in sources
                ],
                season_posters_width=min(
                    (width for width in season_widths if width is not None),
                    default=None,
                ),
                has_incorrect_aspect_ratio=bad_aspect,
                catalog_complete=row.id in complete_ids,
                catalog_themerrdb=row.id in themerrdb_ids,
                metadata_issues=_summary_issues(
                    row, catalog_ids, has_copies=bool(item_copies)
                ),
                catalog_selections=summary_agreement(
                    media_type=row.media_type,
                    poster_upload_hash=poster.upload_hash if poster else None,
                    poster_url=poster.url if poster else None,
                    background_upload_hash=background.upload_hash
                    if background
                    else None,
                    background_url=background.url if background else None,
                    theme_youtube_id=theme.youtube_id if theme else None,
                    entry=public_item,
                    seasons=seasons,
                    season_posters=season_posters.get(public_item.id or 0, {})
                    if public_item
                    else {},
                ),
                last_synced_at=row.last_synced_at,
                last_matched_at=row.last_matched_at,
                server_added_at=row.server_added_at,
            )
        )
    return summaries


async def require_item(db: AsyncSession, item_id: int) -> MediaItem:
    """Return the media item, or raise the public 404 every caller wants."""
    item = await db.get(MediaItem, item_id)
    if not item:
        raise PublicServiceError(404, "Item not found")
    return item


async def emit_library_item_upserted(
    item_id: int,
    source: str,
    publisher: protocols.EventPublisher,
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
    source: str,
    publisher: protocols.EventPublisher,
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
        PublicServiceError: When the item does not exist.
    """
    async with database.read_session() as db:
        (read,) = await media_item_reads_with_catalog_status(
            db, [await require_item(db, item_id)]
        )
    return read


async def emit_library_item_removed(
    media_item_id: int,
    media_type: str,
    source: str,
    publisher: protocols.EventPublisher,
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
