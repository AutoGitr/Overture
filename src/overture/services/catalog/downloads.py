"""Queue OvertureDB downloads for local media items."""

lazy import logging
lazy from dataclasses import dataclass
lazy from itertools import batched
lazy from typing import Self

lazy from sqlmodel.ext.asyncio.session import AsyncSession

lazy from overture.db.ledger import local_file, read_asset
lazy from overture.db.models.media_collection import MediaCollection
lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.models.season import Season
lazy from overture.db.session import CHUNK_SIZE, Database
lazy from overture.domain import (
    ITEM_ART_TYPES,
    ArtType,
    AssetStatus,
    IncrementalThemeOrder,
    ServerAsset,
)
lazy from overture.repositories.collections import CollectionRepository
lazy from overture.repositories.media_items import MediaItemRepository
lazy from overture.repositories.seasons import SeasonRepository
lazy from overture.services.catalog.index import CatalogIndex
lazy from overture.services.downloads.collection_theme import (
    collection_theme_unavailable,
    collection_themes_unavailable,
)
lazy from overture.services.downloads.queue import JobTarget
lazy from overture.services.downloads.service import DownloadService
lazy from overture.utils.failures import (
    Failure,
    attempt,
)

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class QueuedDownloads:
    """How many downloads a batch queued, and how many failed to queue."""

    art: int = 0
    themes: int = 0
    errors: int = 0

    def __iadd__(self, other: QueuedDownloads) -> Self:
        self.art += other.art
        self.themes += other.themes
        self.errors += other.errors
        return self

    @property
    def total(self) -> int:
        """How many downloads were queued."""
        return self.art + self.themes


def _art_targets(
    index: CatalogIndex, item: MediaItem, seasons: list[Season]
) -> list[JobTarget]:
    """Return the catalog artwork of the item's slots without a local file.

    Polling only fills in missing files; it never replaces one, whatever its
    origin, and sync has refreshed these facts from disk just before.
    """
    if item.id is None:
        return []
    owners: list[tuple[MediaItem | Season, ArtType]] = [
        (item, art_type) for art_type in ITEM_ART_TYPES
    ]
    owners.extend((season, ArtType.SEASON_POSTER) for season in seasons)
    targets: list[JobTarget] = []
    for owner, art_type in owners:
        season = owner if isinstance(owner, Season) else None
        if local_file(read_asset(owner, art_type.server_asset)) is not None:
            continue
        if url := index.art_url(item, art_type, season=season):
            targets.append(
                JobTarget.art(
                    item.id, art_type, url, season_id=season.id if season else None
                )
            )
    return targets


def _identity(item: MediaItem) -> tuple[int | None, int | None, str | None]:
    return item.tmdb_id, item.tvdb_id, item.imdb_id


async def _queue_item(
    session: AsyncSession,
    index: CatalogIndex,
    item: MediaItem,
    seasons: list[Season],
    *,
    include_art: bool,
    theme_order: IncrementalThemeOrder,
    downloads: DownloadService,
) -> QueuedDownloads:
    """Queue OvertureDB downloads for one item's missing local files.

    A slot with a download already pending keeps it: the catalog only fills
    slots nothing else is filling.
    """
    queued = QueuedDownloads()
    if item.id is None:
        return queued
    if include_art:
        for target in _art_targets(index, item, seasons):
            job = await downloads.queue_job(session, target, supersede=False)
            queued.art += job.created
    theme = read_asset(item, ServerAsset.THEME)
    # A title OvertureDB says has no theme is not given one from another source.
    if (
        theme.needed
        and local_file(theme) is None
        and (youtube_id := index.theme(item, theme_order.sources).value)
    ):
        job = await downloads.queue_job(
            session, JobTarget.theme(item.id, youtube_id), supersede=False
        )
        queued.themes += job.created
    return queued


async def _queue_current(
    item: MediaItem,
    index: CatalogIndex,
    *,
    include_art: bool,
    theme_order: IncrementalThemeOrder,
    downloads: DownloadService,
    database: Database,
) -> QueuedDownloads:
    """Queue one item as it is now, in a transaction of its own."""
    async with (
        downloads.asset_locks.acquire(item.id or 0),
        database.write_session() as session,
    ):
        current = await session.get(MediaItem, item.id)
        # The index matched the IDs read before; a title matched again since
        # may be another entry's.
        if current is None or _identity(current) != _identity(item):
            return QueuedDownloads()
        queued = await _queue_item(
            session,
            index,
            current,
            await SeasonRepository(session).list_tracked_for_item(current.id or 0)
            if include_art
            else [],
            include_art=include_art,
            theme_order=theme_order,
            downloads=downloads,
        )
    await downloads.committed(session)
    return queued


def _counted(title: str, queued: QueuedDownloads | Failure) -> QueuedDownloads:
    """What was queued for *title*; a failure is logged and counted as one."""
    if isinstance(queued, Failure):
        logger.warning(
            "Could not queue OvertureDB's downloads for %s: %s", title, queued.reason
        )
        return QueuedDownloads(errors=1)
    return queued


async def queue_overturedb_downloads_for_items(
    item_ids: list[int],
    *,
    include_art: bool,
    theme_order: IncrementalThemeOrder = IncrementalThemeOrder.OFF,
    downloads: DownloadService,
    database: Database,
) -> QueuedDownloads:
    """Queue OvertureDB art/theme downloads for the supplied local item IDs.

    Each item is queued in a transaction of its own, so one that fails is
    counted and the rest still commit.
    """
    queued = QueuedDownloads()
    if not item_ids or (not include_art and theme_order is IncrementalThemeOrder.OFF):
        return queued

    async with database.read_session() as session:
        items = await MediaItemRepository(session).list_run_targets(
            item_ids=item_ids, include_unmonitored=True
        )
        index = await CatalogIndex.build(session, items)

    for item in items:
        if item.id is None:
            continue
        queued += _counted(
            item.title,
            await attempt(
                f"Queueing downloads for {item.title}",
                _queue_current(
                    item,
                    index,
                    include_art=include_art,
                    theme_order=theme_order,
                    downloads=downloads,
                    database=database,
                ),
            ),
        )
    return queued


async def _queue_collection(
    row: MediaCollection,
    youtube_id: str,
    *,
    downloads: DownloadService,
    database: Database,
) -> QueuedDownloads:
    """Queue the theme of one collection, in a transaction of its own."""
    async with (
        downloads.asset_locks.acquire(f"collection:{row.id}"),
        database.write_session() as session,
    ):
        current = await session.get(MediaCollection, row.id)
        # Only a collection holding no theme at all is filled, and only with
        # its own: it may have been matched again since.
        if (
            current is None
            or current.tmdb_collection_id != row.tmdb_collection_id
            or not current.monitored
            or read_asset(current, ServerAsset.THEME).status is not AssetStatus.MISSING
        ):
            return QueuedDownloads()
        job = await downloads.queue_job(
            session,
            JobTarget.collection_theme(current.id or 0, current.title, youtube_id),
            supersede=False,
        )
    await downloads.committed(session)
    return QueuedDownloads(themes=int(job.created))


async def queue_catalog_themes_for_collections(
    collection_ids: list[int],
    *,
    theme_order: IncrementalThemeOrder,
    downloads: DownloadService,
    database: Database,
) -> QueuedDownloads:
    """Fill newly matched, monitored collections without replacing a theme."""
    queued = QueuedDownloads()
    if not collection_ids or theme_order is IncrementalThemeOrder.OFF:
        return queued
    if collection_themes_unavailable(
        downloads.provider_registry.collection_providers()
    ):
        return queued
    for batch in batched(collection_ids, CHUNK_SIZE, strict=False):
        async with database.read_session() as session:
            rows = await CollectionRepository(session).run_targets(
                collection_ids=list(batch)
            )
            index = await CatalogIndex.build_collections(session, rows)
        for row in rows:
            if row.id is None:
                continue
            if await collection_theme_unavailable(
                row, provider_registry=downloads.provider_registry
            ):
                continue
            pick = index.theme(row, theme_order.sources)
            if pick.value is None:
                continue
            queued += _counted(
                row.title,
                await attempt(
                    f"Queueing the theme of {row.title}",
                    _queue_collection(
                        row, pick.value, downloads=downloads, database=database
                    ),
                ),
            )
    return queued
