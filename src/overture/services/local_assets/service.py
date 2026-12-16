"""The one way Overture learns what is on disk for a library item.

Sync, asset scans, renames, audits, matching and Assets runs all refresh an
item's recorded file facts through :class:`LocalAssets` before they rely on
them, so every decision is made against the database's view of the disk and
that view is updated whenever the disk is read.
"""

lazy from collections import defaultdict
lazy from collections.abc import Awaitable, Callable, Collection, Mapping
lazy from contextlib import aclosing
lazy from pathlib import Path

lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.models.season import Season
lazy from overture.db.session import PAGE_SIZE, Database
lazy from overture.db.stored import stored_id
lazy from overture.domain import MediaType, ServerAsset
lazy from overture.repositories.media_items import MediaItemRepository
lazy from overture.repositories.seasons import SeasonRepository
lazy from overture.schemas.library import LibraryChangeSource
lazy from overture.services.image_workers import ImageWorkers
lazy from overture.services.items.library import (
    emit_library_item_upserted,
    emit_library_items_upserted,
)
lazy from overture.services.local_assets.art import LocalArtInspector
lazy from overture.services.local_assets.theme import refresh_theme
lazy from overture.services.storage.assets import AssetStorage, FolderListing
lazy from overture.services.storage.image_cache import ImageCache
lazy from overture.utils.concurrency import in_order
lazy from overture.utils.path import is_within_roots, real_path
lazy from overture.utils.threads import owned_thread
lazy from overture.ws.events import EventPublisher

#: Items refreshed at once. A refresh mostly waits on the filesystem (a
#: listing and a stat per file), which overlaps well; database writes happen
#: only for changes and queue on the writer lock.
_REFRESH_CONCURRENCY = 8

#: Everything a refresh can read. A caller that relies on some kinds names
#: them, as every kind costs reads: season posters list each season's folder.
ALL_KINDS: frozenset[ServerAsset] = frozenset(ServerAsset)


def _in_scope(
    items: list[MediaItem],
    *,
    real_roots_by_media_type: Mapping[MediaType, tuple[str, ...]] | None,
    folder_paths: set[str] | None,
) -> list[MediaItem]:
    """Keep the items whose folders are in scope, in one worker-thread call."""
    return [
        item
        for item in items
        if item.folder_path
        and (folder_paths is None or real_path(item.folder_path) in folder_paths)
        and (
            real_roots_by_media_type is None
            or is_within_roots(
                item.folder_path, real_roots_by_media_type.get(item.media_type, ())
            )
        )
    ]


def _real_paths(paths: Collection[str | Path]) -> set[str]:
    return {real_path(path) for path in paths}


def _real_roots(
    roots_by_media_type: Mapping[MediaType, Collection[str | Path]],
) -> dict[MediaType, tuple[str, ...]]:
    return {
        media_type: tuple(_real_paths(roots))
        for media_type, roots in roots_by_media_type.items()
    }


class LocalAssets:
    """Refresh the recorded facts of items' local artwork and theme files."""

    def __init__(
        self,
        *,
        asset_storage: AssetStorage,
        image_workers: ImageWorkers,
        image_cache: ImageCache,
        database: Database,
        publisher: EventPublisher,
    ) -> None:
        self.asset_storage = asset_storage
        self._art = LocalArtInspector(asset_storage, image_workers, image_cache)
        self._database = database
        self._publisher = publisher

    @property
    def inspector(self) -> LocalArtInspector:
        """The artwork inspector, for comparing one file on demand."""
        return self._art

    async def refresh(
        self, item_id: int, *, kinds: Collection[ServerAsset] = ALL_KINDS
    ) -> bool:
        """Refresh one item while the caller holds its asset lock.

        Returns:
            Whether anything the library shows for the item changed.
        """
        async with self._database.read_session() as session:
            item = await session.get(MediaItem, item_id)
        if item is None:
            return False
        return await self.refresh_row(item, kinds=kinds)

    async def refresh_row(
        self, item: MediaItem, *, kinds: Collection[ServerAsset] = ALL_KINDS
    ) -> bool:
        """Refresh one item from its row, while the caller holds its asset lock.

        For a caller that has just read or written the row, so it is not read
        again; only a show's seasons are.

        Returns:
            Whether anything the library shows for the item changed.
        """
        seasons_by_item = await self._seasons_by_item([item], kinds)
        return await self._refresh_rows(
            item, seasons_by_item[stored_id(item)], kinds=kinds
        )

    async def _refresh_rows(
        self, item: MediaItem, seasons: list[Season], *, kinds: Collection[ServerAsset]
    ) -> bool:
        """Refresh one item from rows read before its files.

        The rows may be older than the caller's asset lock: every write first
        checks that the row still holds what was inspected, so a download or
        refresh that finished in between is never overwritten.
        """
        # One listing serves the item's artwork, theme and season lookups.
        listing = FolderListing()
        art_types = [art_type for kind in kinds if (art_type := kind.art_type)]
        art_changed = bool(art_types) and await self._art.refresh_item(
            item, seasons, self._database, art_types=art_types, listing=listing
        )
        theme_changed = ServerAsset.THEME in kinds and await refresh_theme(
            item, self.asset_storage, self._database, listing=listing
        )
        return art_changed or theme_changed

    async def refresh_locked(
        self,
        item_id: int,
        *,
        source: LibraryChangeSource,
        kinds: Collection[ServerAsset] = ALL_KINDS,
    ) -> bool:
        """Refresh one item under its asset lock and publish a visible change."""
        async with self.asset_storage.asset_locks.acquire(item_id):
            changed = await self.refresh(item_id, kinds=kinds)
        if changed:
            await emit_library_item_upserted(
                item_id, source, self._publisher, database=self._database
            )
        return changed

    async def reconcile(
        self,
        *,
        source: LibraryChangeSource,
        kinds: Collection[ServerAsset] = ALL_KINDS,
        media_type: MediaType | None = None,
        library_id: str | None = None,
        library_ids: list[str] | None = None,
        item_ids: Collection[int] | None = None,
        roots_by_media_type: Mapping[MediaType, Collection[str | Path]] | None = None,
        folder_paths: Collection[str | Path] | None = None,
        read: Callable[[int], Awaitable[None]] | None = None,
    ) -> None:
        """Refresh every visible item in scope and publish each changed record.

        *read* is told how many items each page refreshed, as it is refreshed.
        """
        selected_ids = list(dict.fromkeys(item_ids)) if item_ids is not None else None
        selected_paths = (
            await owned_thread(_real_paths, folder_paths)
            if folder_paths is not None
            else None
        )
        real_roots = (
            await owned_thread(_real_roots, roots_by_media_type)
            if roots_by_media_type is not None
            else None
        )
        after_id = 0
        while True:
            async with self._database.read_session() as session:
                candidates = await MediaItemRepository(
                    session
                ).list_visible_with_folder_paths(
                    after_id=after_id,
                    limit=PAGE_SIZE,
                    media_type=media_type,
                    library_id=library_id,
                    library_ids=library_ids,
                    item_ids=selected_ids,
                )
            items = await owned_thread(
                _in_scope,
                candidates,
                real_roots_by_media_type=real_roots,
                folder_paths=selected_paths,
            )
            seasons_by_item = await self._seasons_by_item(items, kinds)
            work = [
                (item, stored_id(item), seasons_by_item[stored_id(item)])
                for item in items
            ]
            async with aclosing(
                in_order(
                    work,
                    lambda row: self._refresh_batch_item(*row, kinds=kinds),
                    limit=_REFRESH_CONCURRENCY,
                )
            ) as refreshed:
                changed = [item_id async for item_id in refreshed if item_id]
            await emit_library_items_upserted(
                changed, source, self._publisher, database=self._database
            )
            if read is not None:
                await read(len(work))
            if len(candidates) < PAGE_SIZE:
                return
            after_id = max(stored_id(item) for item in candidates)

    async def _refresh_batch_item(
        self,
        item: MediaItem,
        item_id: int,
        seasons: list[Season],
        *,
        kinds: Collection[ServerAsset],
    ) -> int | None:
        """Refresh one batch item under its asset lock; return its ID if it changed."""
        async with self.asset_storage.asset_locks.acquire(item_id):
            changed = await self._refresh_rows(item, seasons, kinds=kinds)
        return item_id if changed else None

    async def _seasons_by_item(
        self, items: list[MediaItem], kinds: Collection[ServerAsset]
    ) -> defaultdict[int, list[Season]]:
        """Read the seasons of a batch's shows in one query, if *kinds* need them."""
        seasons_by_item: defaultdict[int, list[Season]] = defaultdict(list)
        show_ids = [
            stored_id(item)
            for item in items
            if ServerAsset.SEASON_POSTER in kinds and item.media_type == MediaType.SHOW
        ]
        if show_ids:
            async with self._database.read_session() as session:
                for season in await SeasonRepository(session).list_for_items(show_ids):
                    seasons_by_item[season.media_item_id].append(season)
        return seasons_by_item
