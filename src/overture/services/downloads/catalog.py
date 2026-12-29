"""Queue OvertureDB downloads for local media items."""

lazy import logging
lazy from collections import Counter

lazy from sqlmodel.ext.asyncio.session import AsyncSession

lazy from overture.db.ledger import local_file
lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.models.season import Season
lazy from overture.db.session import Database
lazy from overture.db.stored import stored_id
lazy from overture.domain import (
    IncrementalThemeOrder,
    JobOutcome,
    ServerAsset,
)
lazy from overture.repositories.media_items import MediaItemRepository
lazy from overture.repositories.seasons import SeasonRepository
lazy from overture.services.catalog.index import CatalogIndex
lazy from overture.services.downloads.queue import DownloadQueue
lazy from overture.services.downloads.targets import catalog_pick, title_targets
lazy from overture.utils.failures import (
    Failure,
    attempt,
)
lazy from overture.utils.locks import KeyedLock

logger = logging.getLogger(__name__)


def _identity(item: MediaItem) -> tuple[int | None, int | None, str | None]:
    return item.tmdb_id, item.tvdb_id, item.imdb_id


def _queue_item(
    session: AsyncSession,
    index: CatalogIndex,
    item: MediaItem,
    seasons: list[Season],
    *,
    wanted: list[ServerAsset],
    theme_order: IncrementalThemeOrder,
    downloads: DownloadQueue,
) -> int:
    """Queue what OvertureDB offers for one item's missing files; return how many.

    Only missing files are filled in; one in place stays, whatever its origin,
    and sync has refreshed these facts from disk just before. A slot with a
    download already pending keeps it. A title OvertureDB says has no theme is
    not given one from another source.
    """
    return sum(
        downloads.queue_job(
            session, target.download(offered), item.title, supersede=False
        ).created
        for target in title_targets([item], seasons, wanted)
        if target.asset.needed
        and local_file(target.asset) is None
        and (offered := catalog_pick(target, theme_order.sources, index).value)
    )


async def _queue_current(
    item: MediaItem,
    index: CatalogIndex,
    *,
    wanted: list[ServerAsset],
    theme_order: IncrementalThemeOrder,
    downloads: DownloadQueue,
    asset_locks: KeyedLock[int | str],
    database: Database,
) -> int:
    """Queue one item as it is now, in a transaction of its own."""
    async with (
        asset_locks.acquire(stored_id(item)),
        database.write_session() as session,
    ):
        current = await session.get(MediaItem, stored_id(item))
        # The index matched the IDs read before; a title matched again since
        # may be another entry's.
        if current is None or _identity(current) != _identity(item):
            return 0
        return _queue_item(
            session,
            index,
            current,
            await SeasonRepository(session).of_items(
                [stored_id(current)], tracked=True
            ),
            wanted=wanted,
            theme_order=theme_order,
            downloads=downloads,
        )


async def queue_overturedb_downloads_for_items(
    item_ids: list[int],
    *,
    include_art: bool,
    theme_order: IncrementalThemeOrder,
    downloads: DownloadQueue,
    asset_locks: KeyedLock[int | str],
    database: Database,
) -> Counter[JobOutcome]:
    """Queue OvertureDB art/theme downloads for the supplied local item IDs.

    Each item is queued in a transaction of its own, so one that fails is
    counted as an error and the rest still commit.
    """
    tally = Counter[JobOutcome]()
    wanted = [
        kind
        for kind in ServerAsset
        if (theme_order.sources if kind is ServerAsset.THEME else include_art)
    ]
    if not item_ids or not wanted:
        return tally

    async with database.read_session() as session:
        items = await MediaItemRepository(session).list_run_targets(
            item_ids=item_ids, include_unmonitored=True
        )
        index = await CatalogIndex.build(session, items)

    for item in items:
        queued = await attempt(
            f"Queueing downloads for {item.title}",
            _queue_current(
                item,
                index,
                wanted=wanted,
                theme_order=theme_order,
                downloads=downloads,
                asset_locks=asset_locks,
                database=database,
            ),
        )
        if isinstance(queued, Failure):
            logger.warning(
                "Could not queue OvertureDB's downloads for %s: %s",
                item.title,
                queued.reason,
            )
            tally[JobOutcome.ERROR] += 1
        else:
            tally[JobOutcome.QUEUED] += queued
    return tally
