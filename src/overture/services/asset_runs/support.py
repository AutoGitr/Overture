"""The effects an Assets run has: refreshing files, queueing and reporting.

:func:`refresh_scope` brings the recorded files of saved selections up to
date before planning, so planning keeps only those still on disk.
"""

lazy import asyncio
lazy import logging
lazy from collections.abc import AsyncGenerator, Awaitable, Callable
lazy from contextlib import asynccontextmanager

lazy from sqlmodel.ext.asyncio.session import AsyncSession

lazy from overture.db.ledger import (
    Selection,
    delivery,
    file_facts,
    read_asset,
    record_file,
    selection,
)
lazy from overture.db.models.media_collection import MediaCollection
lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.session import CHUNK_SIZE, Database
lazy from overture.db.stored import stored_id
lazy from overture.domain import JobOutcome, ServerAsset
lazy from overture.jobs.runner import ManagedJob
lazy from overture.jobs.tally import AssetsTally
lazy from overture.media_servers.collections import FolderThemes, theme_support
lazy from overture.media_servers.registry import ProviderRegistry
lazy from overture.repositories.collections import CollectionRepository
lazy from overture.repositories.media_items import MediaItemRepository
lazy from overture.repositories.seasons import SeasonRepository
lazy from overture.schemas.asset_runs import ThemeRunRequest
lazy from overture.services.asset_runs.plan import RunParams, holds, kinds
lazy from overture.services.downloads.collection_theme import theme_folders
lazy from overture.services.downloads.queue import DownloadQueue, JobTarget
lazy from overture.services.downloads.watch import DownloadWatch
lazy from overture.services.local_assets.service import LocalAssets
lazy from overture.services.storage.collection_folders import inspect_theme_file
lazy from overture.utils.errors import ConflictError, NotFoundError
lazy from overture.utils.failures import EXPECTED_ERRORS, attempt, failure_reason
lazy from overture.utils.locks import KeyedLock
lazy from overture.utils.threads import owned_thread
lazy from overture.utils.time import utc_now
lazy from overture.ws.events import EventPublisher

logger = logging.getLogger(__name__)

#: Targets whose sources are asked at once. Asking mostly waits on image
#: downloads or a yt-dlp search, so a few overlap without flooding providers.
DECIDE_CONCURRENCY = 4

#: Why planned targets could not be visited: their row left the library.
LEFT_LIBRARY = "no longer in the library"
#: Why matching artwork was not saved: its link is private or carries credentials.
NOT_PUBLIC_ART_URL = (
    "the matching artwork's link is not a public link Overture can save"
)


async def refresh_folder_themes(
    row: MediaCollection,
    *,
    asset_locks: KeyedLock[int | str],
    provider_registry: ProviderRegistry,
    publisher: EventPublisher,
    database: Database,
) -> MediaCollection:
    """Record the theme file each Jellyfin server's folder holds for *row*."""
    changed = False
    async with asset_locks.acquire(f"collection:{row.id}"):
        async with database.read_session() as session:
            current = await CollectionRepository(session).get(stored_id(row))
        if current is None:
            raise NotFoundError("Collection no longer exists")
        folders = await theme_folders(current, provider_registry)
        if not folders:
            return current
        theme = read_asset(current, ServerAsset.THEME)
        found = [
            (
                folder.destination,
                await owned_thread(
                    inspect_theme_file,
                    folder.path,
                    file_facts(delivery(theme, folder.destination)),
                ),
            )
            for folder in folders
        ]
        if all(
            file_facts(delivery(theme, destination)) == facts
            for destination, facts in found
        ):
            return current
        async with database.write_session() as session:
            current = await CollectionRepository(session).get(stored_id(row))
            if current is None:
                raise NotFoundError("Collection no longer exists")
            now = utc_now()
            latest_theme = read_asset(current, ServerAsset.THEME)
            for destination, facts in found:
                if file_facts(delivery(latest_theme, destination)) != facts:
                    record_file(
                        current,
                        ServerAsset.THEME,
                        facts,
                        destination=destination,
                        at=now,
                    )
                    changed = True
            if changed:
                session.add(current)
    if changed:
        await publisher.broadcast(
            "collection.updated", {"collection_id": current.id, "titles": False}
        )
    return current


async def _refresh_collection_theme_folders(
    params: ThemeRunRequest,
    *,
    asset_locks: KeyedLock[int | str],
    provider_registry: ProviderRegistry,
    publisher: EventPublisher,
    database: Database,
) -> None:
    """Refresh recorded Jellyfin theme files for collections in scope."""
    if not any(
        isinstance(theme_support(provider.collections), FolderThemes)
        and provider.server.collections_path is not None
        for provider in provider_registry.collection_providers()
    ):
        return
    after = 0
    while True:
        async with database.read_session() as session:
            rows = await CollectionRepository(session).run_targets(
                after=after,
                collection_ids=params.collection_ids,
                collection_groups=params.collection_groups,
                include_unmonitored=params.include_unmonitored,
            )
        if not rows:
            return
        for row in rows:
            if holds(read_asset(row, ServerAsset.THEME)):
                # A failure is met again, and reported, when the target is visited.
                await attempt(
                    f"Refreshing the theme files of collection {row.id}",
                    refresh_folder_themes(
                        row,
                        asset_locks=asset_locks,
                        provider_registry=provider_registry,
                        publisher=publisher,
                        database=database,
                    ),
                )
        after = rows[-1].id or after


async def refresh_scope(
    params: RunParams,
    *,
    local_assets: LocalAssets,
    asset_locks: KeyedLock[int | str],
    provider_registry: ProviderRegistry,
    publisher: EventPublisher,
    database: Database,
) -> None:
    """Record the files of what the run's slots hold as they are, before planning.

    Planning keeps what a slot holds on the strength of its recorded file: a
    saved selection, or a theme in place. A file deleted or replaced since the
    last refresh has to be seen first. Only titles and collection theme
    folders with such a file of the run's kinds are refreshed, for those kinds
    alone, and an unchanged file costs one stat without being read. Every other
    target is visited, or decided without its files, and a visit refreshes the
    files it decides on.
    """
    themes = isinstance(params, ThemeRunRequest)
    wanted = kinds(params)
    if themes and params.collection_scope:
        await _refresh_collection_theme_folders(
            params,
            asset_locks=asset_locks,
            provider_registry=provider_registry,
            publisher=publisher,
            database=database,
        )
    if params.collection_scope and not params.library_ids:
        return
    after_id = 0
    while True:
        async with database.read_session() as session:
            item_ids = await MediaItemRepository(session).run_target_ids_keeping_files(
                params.library_ids,
                kinds=wanted,
                item_ids=params.item_ids,
                include_unmonitored=params.include_unmonitored,
                after_id=after_id,
                limit=CHUNK_SIZE,
            )
        if item_ids:
            await local_assets.reconcile(
                item_ids=item_ids,
                kinds=wanted,
                source="assets.themes" if themes else "assets.art",
            )
        if len(item_ids) < CHUNK_SIZE:
            return
        after_id = item_ids[-1]


async def queue_and_report(
    job: ManagedJob[AssetsTally],
    target: str,
    reason: str,
    queue: Callable[[], Awaitable[bool]],
) -> bool:
    """Queue one download and log what happened to it.

    Returns:
        Whether the target ended with a download queued, by this run or an
        identical earlier request.
    """
    try:
        created = await queue()
    except SelectionChangedError:
        await job.report(
            JobOutcome.SKIPPED,
            target,
            f"{reason}; not queued: the selection changed during the run",
        )
        return False
    except EXPECTED_ERRORS as exc:
        await job.report(
            JobOutcome.ERROR,
            target,
            f"could not queue the download ({reason}): {failure_reason(exc)}",
        )
        return False
    if created:
        await job.report(JobOutcome.QUEUED, target, reason)
    else:
        await job.report(
            JobOutcome.SKIPPED,
            target,
            f"{reason}; an identical download is already queued or running",
        )
    return True


class SelectionChangedError(ConflictError):
    """The slot no longer holds the selection a run planned its download with."""


async def _holds_selection(
    session: AsyncSession, target: JobTarget, planned: Selection | None
) -> bool:
    """Return whether *target*'s asset still holds the *planned* selection."""
    kind = target.art_type.server_asset if target.art_type else ServerAsset.THEME
    if target.collection_id is not None:
        collection = await session.get(MediaCollection, target.collection_id)
        if collection is None or collection.last_synced_at is None:
            return False
        return selection(read_asset(collection, kind)) == planned
    item = await session.get(MediaItem, target.media_item_id)
    if item is None:
        return False
    owner = (
        item
        if target.art_type is None
        else await SeasonRepository(session).art_owner(
            item, target.art_type, target.season_id
        )
    )
    return owner is not None and selection(read_asset(owner, kind)) == planned


async def queue_download(
    target: JobTarget,
    *,
    planned: Selection | None,
    downloads: DownloadQueue,
    asset_locks: KeyedLock[int | str],
    on_queued: Callable[[str], None],
    database: Database,
) -> bool:
    """Queue one download in a transaction of its own; return whether it is new.

    *planned* is the asset's selection when the run decided on *target*.

    Raises:
        SelectionChangedError: When the slot's selection changed since, or its item
            left the library: a newer choice is not superseded by the run's.
    """
    async with (
        asset_locks.acquire(target.slot.lock_key),
        database.write_session() as session,
    ):
        if not await _holds_selection(session, target, planned):
            raise SelectionChangedError
        job_id, created = await downloads.queue_job(session, target)
    if created:
        on_queued(job_id)
    await downloads.committed(session)
    return created


@asynccontextmanager
async def report_downloads(
    job: ManagedJob[AssetsTally],
    watch: DownloadWatch,
    *,
    downloads: DownloadQueue,
) -> AsyncGenerator[None]:
    """Report downloads concurrently while the caller queues more work.

    Closing the context says matching is over. The reporter then stays alive
    until the last queued download settles, so completion means every file
    is on disk, identical already, or reported as failed.
    """

    async def publish() -> None:
        async for outcome in watch.stream():
            job.tally.settled += 1
            if outcome.cancelled:
                await job.report(
                    JobOutcome.SKIPPED,
                    outcome.target,
                    "download cancelled before it finished",
                    finished=False,
                )
            elif outcome.error:
                await job.report(
                    JobOutcome.ERROR,
                    outcome.target,
                    f"download failed: {outcome.error}",
                    finished=False,
                )
            elif outcome.unchanged:
                await job.report(
                    JobOutcome.DOWNLOADED,
                    outcome.target,
                    "download is identical to the local file; kept on disk",
                    finished=False,
                )
            else:
                await job.report(
                    JobOutcome.DOWNLOADED,
                    outcome.target,
                    outcome.destination,
                    finished=False,
                )
            if job.stop_requested():
                return

    async def monitor_stop() -> None:
        await job.context.stop_event.wait()
        await downloads.cancel_watch(watch)

    reporter = asyncio.create_task(publish())
    stopper = asyncio.create_task(monitor_stop())
    try:
        try:
            yield
        finally:
            watch.close()
            if job.stop_requested():
                job.context.stop_event.set()
            done, _ = await asyncio.wait(
                (reporter, stopper), return_when=asyncio.FIRST_COMPLETED
            )
            if stopper in done or job.stop_requested():
                job.context.stop_event.set()
                await stopper
                # A match already in flight may queue a job after the first
                # cancellation. Matching is over, so this is the final set.
                await downloads.cancel_watch(watch)
            await reporter
    finally:
        reporter.cancel()
        stopper.cancel()
        await asyncio.gather(reporter, stopper, return_exceptions=True)


class CheckedStamper:
    """Buffers ``last_matched_at`` stamps and writes them a batch at a time.

    Owners accumulate here and leave as one statement per table, rather than
    opening a write transaction per target.
    """

    def __init__(self, *, database: Database) -> None:
        """Start empty, flushing once a batch of targets is buffered."""
        self._database = database
        self._flush_lock = asyncio.Lock()
        self._item_ids: set[int] = set()
        self._season_ids: set[int] = set()
        self._collection_ids: set[int] = set()

    async def add(
        self,
        *,
        item_id: int | None = None,
        season_id: int | None = None,
        collection_id: int | None = None,
    ) -> None:
        """Buffer one checked owner, flushing when the batch is full."""
        for ids, value in (
            (self._item_ids, item_id),
            (self._season_ids, season_id),
            (self._collection_ids, collection_id),
        ):
            if value is not None:
                ids.add(value)
        buffered = (
            len(self._item_ids) + len(self._season_ids) + len(self._collection_ids)
        )
        if buffered >= CHUNK_SIZE:
            await self.flush()

    async def flush(self) -> None:
        """Write every buffered stamp and start the next batch."""
        async with self._flush_lock:
            if not (self._item_ids or self._season_ids or self._collection_ids):
                return
            item_ids, self._item_ids = self._item_ids, set()
            season_ids, self._season_ids = self._season_ids, set()
            collection_ids, self._collection_ids = self._collection_ids, set()
            now = utc_now()
            try:
                async with self._database.write_session() as session:
                    await MediaItemRepository(session).mark_matched(item_ids, now)
                    await SeasonRepository(session).mark_matched(season_ids, now)
                    await CollectionRepository(session).mark_matched(
                        collection_ids, now
                    )
            except BaseException:
                self._item_ids.update(item_ids)
                self._season_ids.update(season_ids)
                self._collection_ids.update(collection_ids)
                raise
