"""Queue OvertureDB downloads for local media items."""

lazy import logging
lazy from dataclasses import dataclass
lazy from typing import Self

lazy from sqlmodel.ext.asyncio.session import AsyncSession

lazy from overture.db.ledger import local_file, read_asset
lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.models.season import Season
lazy from overture.db.session import Database
lazy from overture.db.stored import stored_id
lazy from overture.domain import (
    ITEM_ART_TYPES,
    ArtType,
    IncrementalThemeOrder,
    ServerAsset,
)
lazy from overture.repositories.media_items import MediaItemRepository
lazy from overture.repositories.seasons import SeasonRepository
lazy from overture.services.catalog.index import CatalogIndex
lazy from overture.services.downloads.queue import DownloadQueue, JobTarget
lazy from overture.utils.failures import (
    Failure,
    attempt,
)
lazy from overture.utils.locks import KeyedLock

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
    owners: list[tuple[MediaItem | Season, ArtType]] = [
        (item, art_type) for art_type in ITEM_ART_TYPES
    ]
    owners.extend((season, ArtType.SEASON_POSTER) for season in seasons)
    item_id = stored_id(item)
    targets: list[JobTarget] = []
    for owner, art_type in owners:
        season = owner if isinstance(owner, Season) else None
        if local_file(read_asset(owner, art_type.server_asset)) is not None:
            continue
        if url := index.art_url(item, art_type, season=season):
            targets.append(
                JobTarget.art(
                    item_id,
                    art_type,
                    url,
                    season_id=stored_id(season) if season else None,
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
    downloads: DownloadQueue,
) -> QueuedDownloads:
    """Queue OvertureDB downloads for one item's missing local files.

    A slot with a download already pending keeps it: the catalog only fills
    slots nothing else is filling.
    """
    queued = QueuedDownloads()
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
            session, JobTarget.theme(stored_id(item), youtube_id), supersede=False
        )
        queued.themes += job.created
    return queued


async def _queue_current(
    item: MediaItem,
    index: CatalogIndex,
    *,
    include_art: bool,
    theme_order: IncrementalThemeOrder,
    downloads: DownloadQueue,
    asset_locks: KeyedLock[int | str],
    database: Database,
) -> QueuedDownloads:
    """Queue one item as it is now, in a transaction of its own."""
    async with (
        asset_locks.acquire(stored_id(item)),
        database.write_session() as session,
    ):
        current = await session.get(MediaItem, stored_id(item))
        # The index matched the IDs read before; a title matched again since
        # may be another entry's.
        if current is None or _identity(current) != _identity(item):
            return QueuedDownloads()
        queued = await _queue_item(
            session,
            index,
            current,
            await SeasonRepository(session).list_tracked_for_item(stored_id(current))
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
    downloads: DownloadQueue,
    asset_locks: KeyedLock[int | str],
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
                    asset_locks=asset_locks,
                    database=database,
                ),
            ),
        )
    return queued
