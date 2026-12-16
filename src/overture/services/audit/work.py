"""Audit work planning."""

lazy from collections import defaultdict
lazy from collections.abc import Awaitable, Callable, Collection
lazy from dataclasses import dataclass
lazy from datetime import date
lazy from pathlib import Path

lazy from overture.db.ledger import read_asset
lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.models.season import Season
lazy from overture.db.models.settings import get_app_settings
lazy from overture.db.session import CHUNK_SIZE, Database
lazy from overture.db.stored import stored_id
lazy from overture.domain import (
    ITEM_ART_TYPES,
    ArtType,
    MediaSortKey,
    MediaType,
    ServerAsset,
    media_sort_key,
)
lazy from overture.repositories.collections import CollectionRepository
lazy from overture.repositories.media_items import MediaItemRepository
lazy from overture.repositories.seasons import SeasonRepository
lazy from overture.schemas.audit import AuditRequest
lazy from overture.services.collection_policy.effective import (
    out_of_season,
    resolve_policy,
)
lazy from overture.services.local_assets.service import LocalAssets
lazy from overture.services.storage.assets import AssetStorage, FolderListing
lazy from overture.utils.path import is_within_roots, real_path
lazy from overture.utils.threads import owned_thread


@dataclass(slots=True, frozen=True)
class AuditTarget:
    """One local file an audit compares: an artwork slot, or the theme."""

    item_id: int
    #: The artwork slot, or ``None`` for the item's theme.
    art_type: ArtType | None = None
    season_id: int | None = None

    @property
    def asset(self) -> ServerAsset:
        """The media-server asset the target is compared with."""
        return (
            ServerAsset.THEME if self.art_type is None else self.art_type.server_asset
        )


@dataclass(slots=True, frozen=True)
class CollectionAuditTarget:
    """One asset Overture holds for a collection, which an audit compares."""

    collection_id: int
    asset: ServerAsset


#: What an audit compares: an item's local file, or a collection's asset.
type AuditWork = AuditTarget | CollectionAuditTarget


def item_in_selected_roots(item: MediaItem, real_roots: Collection[Path]) -> bool:
    """Return whether an item's folder lies in one of the resolved roots."""
    return bool(item.folder_path) and is_within_roots(item.folder_path, real_roots)


def item_audit_work(
    item: MediaItem,
    art_types: Collection[ArtType],
    seasons: list[Season],
    asset_storage: AssetStorage,
    *,
    check_themes: bool,
) -> list[AuditTarget]:
    """Return one item's targets whose local files exist, reading each folder once.

    They are always in the order its results are listed: poster, background,
    season posters (*seasons*, in order), then theme.
    """
    item_id = item.id
    if item_id is None:
        return []
    listing = FolderListing()
    work = [
        AuditTarget(item_id, art_type)
        for art_type in ITEM_ART_TYPES
        if art_type in art_types
        and asset_storage.find_local_art_path(art_type, item=item, listing=listing)
        is not None
    ]
    work.extend(
        AuditTarget(item_id, ArtType.SEASON_POSTER, season.id)
        for season in seasons
        if asset_storage.find_local_art_path(
            ArtType.SEASON_POSTER, item=item, season=season, listing=listing
        )
        is not None
    )
    if (
        check_themes
        and asset_storage.local_theme_path(item, listing=listing) is not None
    ):
        work.append(AuditTarget(item_id))
    return work


def _select(
    items: list[MediaItem], roots: dict[MediaType, list[Path]]
) -> list[MediaItem]:
    """Keep the items whose folders lie under the selected roots of their type."""
    return [
        item
        for item in items
        if item_in_selected_roots(item, roots.get(item.media_type, ()))
    ]


def _inspect(
    params: AuditRequest,
    items: list[MediaItem],
    seasons: list[Season],
    asset_storage: AssetStorage,
) -> list[tuple[MediaSortKey, list[AuditTarget]]]:
    """Return each item's targets: the files of the audited types present now."""
    seasons_by_item: defaultdict[int, list[Season]] = defaultdict(list)
    for season in seasons:
        seasons_by_item[season.media_item_id].append(season)
    return [
        (
            media_sort_key(item.media_type, item.title, item.id),
            item_audit_work(
                item,
                params.art_types,
                seasons_by_item[stored_id(item)],
                asset_storage,
                check_themes=params.check_themes,
            ),
        )
        for item in items
    ]


async def plan_audit(
    params: AuditRequest,
    local_assets: LocalAssets,
    *,
    database: Database,
    chunk: int = CHUNK_SIZE,
    read: Callable[[int], Awaitable[None]] | None = None,
) -> list[AuditTarget]:
    """Return every local asset the audit will compare, movies then shows by title.

    Only monitored items in scope are read: their theme records are refreshed
    when themes are audited, and only files present now become targets.
    *read* is told how many targets each chunk found, as it is inspected.
    """
    roots = {
        media_type: [Path(real_path(root)) for root in folders]
        for media_type, folders in (
            (MediaType.MOVIE, params.movie_folders),
            (MediaType.SHOW, params.show_folders),
        )
    }
    planned: list[tuple[MediaSortKey, list[AuditTarget]]] = []
    after_id = 0
    while True:
        async with database.read_session() as session:
            items = await MediaItemRepository(session).list_monitored_with_folder_paths(
                item_ids=params.item_ids, after_id=after_id, limit=chunk
            )
        selected = (
            items
            if params.item_ids is not None
            else await owned_thread(_select, items, roots)
        )
        if params.check_themes and selected:
            await local_assets.reconcile(
                item_ids=[item.id for item in selected if item.id is not None],
                kinds={ServerAsset.THEME},
                source="audit",
            )
        show_ids = [
            item.id
            for item in selected
            if item.media_type is MediaType.SHOW and item.id is not None
        ]
        async with database.read_session() as session:
            seasons = (
                await SeasonRepository(session).list_tracked_for_items(
                    show_ids, ordered=True
                )
                if ArtType.SEASON_POSTER in params.art_types
                else []
            )
        inspected = await owned_thread(
            _inspect, params, selected, seasons, local_assets.asset_storage
        )
        planned.extend(inspected)
        if read is not None:
            await read(sum(len(targets) for _, targets in inspected))
        if len(items) < chunk:
            return [target for _, targets in sorted(planned) for target in targets]
        after_id = max(stored_id(item) for item in items)


async def plan_collection_audit(
    params: AuditRequest, *, database: Database, today: date
) -> list[CollectionAuditTarget]:
    """Return each collection image or theme Overture holds, by title.

    A collection out of season that no server holds is left out: its sync took
    it off the servers, and the one that puts it back sends its art and theme.
    """
    async with database.read_session() as session:
        rows = await CollectionRepository(session).list_listed()
        settings = await get_app_settings(session)
    planned: list[CollectionAuditTarget] = []
    for row in sorted(rows, key=lambda row: (row.title.casefold(), stored_id(row))):
        if not row.copies and out_of_season(
            resolve_policy(settings, row.group, row.rule), today
        ):
            continue
        planned.extend(
            CollectionAuditTarget(stored_id(row), art_type.server_asset)
            for art_type in ITEM_ART_TYPES
            if art_type in params.art_types
            and read_asset(row, art_type.server_asset).content_hash is not None
        )
        if (
            params.check_themes
            and read_asset(row, ServerAsset.THEME).content_hash is not None
        ):
            planned.append(CollectionAuditTarget(stored_id(row), ServerAsset.THEME))
    return planned
