"""Application-owned media-server reconciliation."""

lazy from collections import Counter
lazy from collections.abc import (
    Sequence,
)
lazy from dataclasses import dataclass, field
lazy from typing import Any

lazy from sqlmodel import col, select

lazy from overture.config import Settings
lazy from overture.db.ledger import read_asset
lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.models.settings import get_app_settings
lazy from overture.db.session import PAGE_SIZE, Database
lazy from overture.domain import (
    AutoUnmonitor,
    JobOutcome,
    MediaType,
    ServerAsset,
)
lazy from overture.jobs.progress_log import Report
lazy from overture.media_servers.adapters import (
    ServerItem,
    ServerSection,
)
lazy from overture.media_servers.base import BaseMediaServerProvider
lazy from overture.repositories.collections import CollectionRepository
lazy from overture.repositories.copies import CopyRepository
lazy from overture.repositories.libraries import LibraryRepository
lazy from overture.repositories.media_items import MediaItemRepository
lazy from overture.repositories.saved_schedules import SavedScheduleRepository
lazy from overture.services.downloads.queue import DownloadQueue
lazy from overture.services.downloads.selections import queue_saved_selection_downloads
lazy from overture.services.local_assets.service import LocalAssets
lazy from overture.services.sync.art_urls import resolve_provider_art_urls
lazy from overture.services.sync.item_sync import (
    SyncItemResult,
    find_existing_item,
    find_kept_items,
    sync_item,
)
lazy from overture.services.sync.staging import StagedListing
lazy from overture.utils.errors import ConflictError
lazy from overture.utils.failures import Failure, attempt
lazy from overture.utils.locks import KeyedLock
lazy from overture.utils.time import utc_now
lazy from overture.ws.events import EventPublisher


def _sync_outcome(result: SyncItemResult) -> tuple[JobOutcome, str]:
    """Say what the sync did with one server item, and why."""
    if result.created:
        return JobOutcome.ADDED, "new library item"
    if result.changes:
        return JobOutcome.UPDATED, f"changed: {', '.join(result.changes)}"
    return JobOutcome.UNCHANGED, "matches the media server and the local files"


@dataclass(slots=True)
class ServerRun:
    """One server's part of a sync, and what came of it so far."""

    server_id: int
    report: Report
    #: The configured servers before it in MEDIA_SERVERS, whose copies lead.
    earlier: frozenset[int] = frozenset()
    #: The titles its items were stored as; each stands for one item.
    claimed: set[int] = field(default_factory=set[int])
    #: The titles it added to the library.
    created: list[int] = field(default_factory=list[int])
    #: How many titles moved from one library to another, by
    #: ``(library, media type, new library)``.
    moves: Counter[tuple[str, MediaType, str]] = field(
        default_factory=Counter[tuple[str, MediaType, str]]
    )

    def store(self, server_item: ServerItem, result: SyncItemResult) -> None:
        """Count one item as stored."""
        self.claimed.add(result.item_id)
        if result.created:
            self.created.append(result.item_id)
        for left in result.left_libraries:
            self.moves[left, server_item.media_type, server_item.library_id] += 1


class LibraryReconciler:
    """Reconcile normalized provider DTOs into Overture application state."""

    def __init__(
        self,
        *,
        publisher: EventPublisher,
        local_assets: LocalAssets,
        downloads: DownloadQueue,
        asset_locks: KeyedLock[int | str],
        app_config: Settings,
        database: Database,
    ) -> None:
        self._app_config = app_config
        self._database = database
        self.publisher = publisher
        self.local_assets = local_assets
        self._downloads = downloads
        self._asset_locks = asset_locks

    async def record_libraries(
        self, server_id: int, sections: Sequence[ServerSection]
    ) -> None:
        """Store the libraries a server lists, which its items are filed under."""
        async with self._database.write_session() as session:
            await LibraryRepository(session).record(server_id, sections, utc_now())

    async def follow_moved_libraries(
        self, moves: Counter[tuple[str, MediaType, str]]
    ) -> list[tuple[str, str]]:
        """Point what named a library no server lists any more at its successor.

        A library's successor is the listed library most of its titles moved
        to, on its own server or, after a server left MEDIA_SERVERS, on
        another. Returns each ``(library, successor)`` followed.
        """
        if not moves:
            return []
        followed: list[tuple[str, str]] = []
        async with self._database.write_session() as session:
            listed = {
                (library.id, library.media_type)
                for library in await LibraryRepository(session).listed()
            }
            successors: dict[tuple[str, MediaType], Counter[str]] = {}
            for (library_id, media_type, moved_to), count in moves.items():
                successors.setdefault((library_id, media_type), Counter())[
                    moved_to
                ] += count
            for (library_id, media_type), counts in successors.items():
                if (library_id, media_type) in listed:
                    continue
                [(successor, _)] = counts.most_common(1)
                if (successor, media_type) not in listed:
                    continue
                await CollectionRepository(session).move_library(
                    library_id, media_type, successor
                )
                await SavedScheduleRepository(session).move_library(
                    library_id, successor
                )
                followed.append((library_id, successor))
        return followed

    async def fill_deferred_credits(
        self, provider: BaseMediaServerProvider[Any], server_items: list[ServerItem]
    ) -> None:
        """Fill credits a listing omitted, asking the server only on change.

        A title whose ``credits_etag`` matches a stored row keeps that row's
        credits; the rest are fetched in one batch. A title the server no
        longer returns loses its Etag, so the next sync asks again.
        """
        deferred = [item for item in server_items if item.credits_etag is not None]
        if not deferred:
            return
        async with self._database.read_session() as session:
            stored = await CopyRepository(session).credits_by_version(
                provider.server_id, {item.id for item in deferred}
            )
        changed: list[ServerItem] = []
        for item in deferred:
            key = (item.id, item.credits_etag or "")
            if key in stored:
                item.credits = stored[key]
            else:
                changed.append(item)
        if not changed:
            return
        fetched = await provider.get_credits([item.id for item in changed])
        for item in changed:
            if item.id in fetched:
                item.credits = fetched[item.id]
            else:
                item.credits_etag = None

    async def sync_staged(
        self, listing: StagedListing, run: ServerRun, *, library_ids: list[str] | None
    ) -> None:
        """Reconcile a server's complete listing, a page at a time.

        What the listing leaves out, of *library_ids* when given, is marked
        removed. The caller has already counted the listing into its total.
        """
        after_rowid = 0
        while rows := await listing.batch(after_rowid):
            after_rowid = rows[-1][0]
            await self.reconcile([item for _, item in rows], run)
        await self._mark_missing(listing, run, library_ids)

    async def reconcile(self, server_items: list[ServerItem], run: ServerRun) -> None:
        """Store server items in order, one transaction each, and report each.

        They are stamped as synced together, so an unchanged item's own
        transaction stays empty.
        """
        async with self._database.read_session() as session:
            auto_unmonitor = (await get_app_settings(session)).auto_unmonitor
            kept = await find_kept_items(session, run.server_id, server_items)
        synced: list[int] = []
        for server_item in server_items:
            stored = await attempt(
                f"Reconciling {server_item.title} ({server_item.id})",
                self._reconcile_one(
                    server_item,
                    run,
                    kept=kept.get((server_item.id, server_item.media_type)),
                    auto_unmonitor=auto_unmonitor,
                ),
            )
            if isinstance(stored, Failure):
                outcome, reason = JobOutcome.ERROR, stored.reason
            else:
                synced.append(stored.item_id)
                run.store(server_item, stored)
                outcome, reason = _sync_outcome(stored)
            await run.report(outcome, server_item.title, reason)
        async with self._database.write_session() as session:
            await MediaItemRepository(session).mark_synced(synced, utc_now())

    async def _mark_missing(
        self, listing: StagedListing, run: ServerRun, library_ids: list[str] | None
    ) -> None:
        """Mark the server's copies its complete listing left out as removed.

        A title is hidden once no server lists it any more.
        """
        after_id = 0
        while True:
            async with self._database.read_session() as session:
                current = await CopyRepository(session).identities(
                    run.server_id, library_ids, after_id=after_id, limit=PAGE_SIZE
                )
            if not current:
                return
            after_id = current[-1].copy_id
            listed = await listing.listed(
                [(copy.media_type, copy.server_item_id) for copy in current]
            )
            missing = [
                copy.copy_id
                for copy in current
                if (copy.media_type, copy.server_item_id) not in listed
            ]
            async with self._database.write_session() as session:
                gone = await CopyRepository(session).mark_removed(missing, utc_now())
                removed = (
                    await session.exec(
                        select(MediaItem).where(col(MediaItem.id).in_(gone))
                    )
                ).all()
            if gone:
                self.publisher.publish("library.items.removed", {"item_ids": gone})
            for item in removed:
                await run.report(
                    JobOutcome.REMOVED,
                    item.title,
                    "no longer on the media server; hidden from the library",
                    # Not one of the listed items the run counts through.
                    finished=False,
                )
            if len(current) < PAGE_SIZE:
                return

    async def _reconcile_one(
        self,
        server_item: ServerItem,
        run: ServerRun,
        *,
        kept: MediaItem | None,
        auto_unmonitor: AutoUnmonitor,
    ) -> SyncItemResult:
        """Store one server item as the title it matches, or as a new one.

        One item is the unit of work, so it is also the unit of transaction:
        an item that fails rolls back only itself, and the write lock is held
        for the rows it touches rather than for its neighbours as well. The
        match is checked again under the lock before anything is written.

        *kept* is the title the server keeps the item as, read with its batch:
        what a lookup finds first, unless the run has claimed it since.

        Raises:
            ConflictError: The item matches another title once it holds the lock.
        """
        expected = kept
        if expected is None or expected.id in run.claimed:
            async with self._database.read_session() as session:
                expected = await find_existing_item(
                    session, run.server_id, server_item, run.claimed
                )
        resolved = await resolve_provider_art_urls(
            server_item, app_config=self._app_config
        )
        expected_id = expected.id if expected is not None else None
        # Overture finds the folder of a title it knew without one.
        gains_folder = (
            expected is not None
            and expected.folder_path is None
            and bool(server_item.folder_path)
        )
        lock_key = expected_id or (
            f"sync:{run.server_id}:{server_item.media_type}:{server_item.id}"
        )
        async with self._asset_locks.acquire(lock_key):
            async with self._database.write_session() as session:
                current = await find_existing_item(
                    session, run.server_id, server_item, run.claimed
                )
                if (current.id if current is not None else None) != expected_id:
                    raise ConflictError("Media item changed during reconciliation")
                # The choice saved before this sync, not one the local
                # refresh below adopts from the file it finds.
                saved_theme = (
                    read_asset(current, ServerAsset.THEME).youtube_id
                    if current is not None
                    else None
                )
                result = await sync_item(
                    session,
                    server_item,
                    resolved,
                    current,
                    server_id=run.server_id,
                    earlier=run.earlier,
                    auto_unmonitor=auto_unmonitor,
                )
            if server_item.folder_path or (
                expected is not None and expected.folder_path
            ):
                if current is None:
                    async with self._asset_locks.acquire(result.item_id):
                        changed = await self.local_assets.refresh(result.item_id)
                else:
                    # Refreshed directly under the active item lock.
                    changed = await self.local_assets.refresh_row(current)
                if changed:
                    result.changes.append("local files")
            # A title with a newly discovered folder downloads its saved selections.
            if gains_folder and await queue_saved_selection_downloads(
                result.item_id,
                youtube_id=saved_theme,
                downloads=self._downloads,
                database=self._database,
            ):
                result.changes.append("saved selections downloading")
        return result
