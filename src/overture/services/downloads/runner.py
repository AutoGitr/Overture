"""The download workers, and how one download runs."""

lazy import asyncio
lazy from collections.abc import Awaitable, Callable
lazy from contextlib import nullcontext
lazy from functools import partial

lazy from sqlmodel.ext.asyncio.session import AsyncSession

lazy from overture.config import Settings
lazy from overture.db.ledger import (
    FileFacts,
    read_asset,
    record_file,
    record_written,
    selection,
)
lazy from overture.db.models.media_collection import MediaCollection
lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.session import Database
lazy from overture.db.stored import stored_id
lazy from overture.domain import ArtType, DownloadStatus, ServerAsset
lazy from overture.media_servers.registry import ProviderRegistry
lazy from overture.repositories.seasons import SeasonRepository
lazy from overture.schemas.art import SaveCollectionArtRequest
lazy from overture.services.collection_policy.delivery import CollectionDelivery
lazy from overture.services.collection_policy.locks import COLLECTIONS_LOCK
lazy from overture.services.collection_policy.themes import theme_found_by
lazy from overture.services.downloads.art import DownloadArtHandler
lazy from overture.services.downloads.queue import (
    Download,
    DownloadQueue,
    JobTarget,
    TargetGoneError,
)
lazy from overture.services.downloads.theme import DownloadThemeHandler
lazy from overture.services.items.completion import auto_unmonitor_completed
lazy from overture.services.items.library import emit_library_item_upserted
lazy from overture.services.servers.identity import resolve_owners
lazy from overture.services.storage import media_files
lazy from overture.services.storage.assets import AssetStorage, require_folder_path
lazy from overture.services.storage.content import Chosen
lazy from overture.services.storage.media_files import StoredFile
lazy from overture.utils.failures import Failure, attempt
lazy from overture.utils.locks import KeyedLock
lazy from overture.utils.progress import ProgressUpdate
lazy from overture.utils.threads import finish, owned_thread
lazy from overture.utils.waiting import waited_on
lazy from overture.ws.events import EventPublisher

#: Fetches the art chosen for a collection, waiting out a host's rate limit.
type FetchCollectionArt = Callable[
    [int, ArtType, SaveCollectionArtRequest], Awaitable[Chosen]
]


class DownloadRunner:
    """The workers that take queued downloads, and how each one runs.

    A download is fetched, and then written to the title's folders or sent to
    the media servers under its asset lock, and recorded.
    """

    def __init__(
        self,
        *,
        queue: DownloadQueue,
        art_handler: DownloadArtHandler,
        theme_handler: DownloadThemeHandler,
        fetch_collection_art: FetchCollectionArt,
        delivery: CollectionDelivery,
        provider_registry: ProviderRegistry,
        publisher: EventPublisher,
        asset_locks: KeyedLock[int | str],
        app_config: Settings,
        database: Database,
    ) -> None:
        self._queue = queue
        self._database = database
        self.art_handler = art_handler
        self.theme_handler = theme_handler
        self._fetch_collection_art = fetch_collection_art
        self._delivery = delivery
        self._provider_registry = provider_registry
        self._publisher = publisher
        self._asset_locks = asset_locks
        self._art_workers = app_config.ART_DOWNLOAD_WORKERS
        self._theme_workers = app_config.THEME_DOWNLOAD_WORKERS
        self._workers: list[asyncio.Task[None]] = []

    async def start(self) -> None:
        """Start the workers that download artwork, and those that download themes."""
        self._workers = [
            asyncio.create_task(self._work(themes=themes))
            for themes, workers in (
                (False, self._art_workers),
                (True, self._theme_workers),
            )
            for _ in range(workers)
        ]

    async def stop(self) -> None:
        """Close the queue, and stop the workers once every download ended."""
        await self._queue.close()
        for worker in self._workers:
            worker.cancel()
        await asyncio.gather(*self._workers, return_exceptions=True)

    @property
    def healthy(self) -> bool:
        """Whether every worker is taking downloads."""
        return bool(self._workers) and not any(task.done() for task in self._workers)

    async def _work(self, *, themes: bool) -> None:
        """Run the downloads of one lane, one at a time."""
        while True:
            download = await self._queue.next(themes=themes)
            download.task = asyncio.create_task(self.run(download))
            await asyncio.wait([download.task])
            # A download cancelled before it did anything has not said so.
            self._queue.end(download, DownloadStatus.CANCELLED)

    async def run(self, download: Download) -> None:
        """Run one download, and end it."""
        with waited_on() if download.waited_on else nullcontext():
            ended = await attempt(f"Downloading {download.label}", self._run(download))
        if isinstance(ended, Failure):
            self._queue.end(download, DownloadStatus.FAILED, error=ended.reason)

    async def _run(self, download: Download) -> None:
        """Fetch one download, and store it once its asset is free.

        Fetching takes a while, so it holds no lock, and what is stored is
        decided under it: a sync may have moved the title's folder since. A
        cancellation that arrives while the content is being stored waits for
        that to end.
        """
        self._queue.report(download, DownloadStatus.STARTED)
        target = download.target
        try:
            if target.collection_id is None:
                await self._run_item(download)
            else:
                await self._run_collection(download, target.collection_id)
        except TargetGoneError:
            self._queue.end(download, DownloadStatus.CANCELLED)

    async def _progress(self, download: Download, update: ProgressUpdate) -> None:
        self._queue.report(download, DownloadStatus.PROGRESS, **update._asdict())

    async def _item(self, download: Download) -> MediaItem:
        async with self._database.read_session() as session:
            item = await session.get(MediaItem, download.target.media_item_id)
        if item is None:
            raise TargetGoneError
        return item

    async def _run_item(self, download: Download) -> None:
        target = download.target
        themes = target.asset is ServerAsset.THEME
        require_folder_path(await self._item(download))
        progress = partial(self._progress, download)
        chosen = (
            await self.theme_handler.fetch(target.source, progress)
            if themes
            else await self.art_handler.fetch(target, progress)
        )
        async with self._asset_locks.acquire(target.lock_key):
            item = await self._item(download)
            root = require_folder_path(item)
            copies = await resolve_owners(
                stored_id(item),
                None,
                database=self._database,
                provider_registry=self._provider_registry,
            )
            paths = (
                [AssetStorage.resolve_theme_path(root)]
                if themes
                else await self.art_handler.paths(
                    target,
                    item,
                    chosen.content.extension,
                    {copy.provider.server_type for copy in copies},
                )
            )
            written = await finish(self._store_files(download, chosen, paths, root))
        # A season poster is the season's: it unlocks nothing of the title.
        unlock = () if target.season_id is not None else (target.asset,)
        if written:
            for copy in copies:
                await copy.refresh(item.title, unlock=unlock)

    async def _store_files(
        self, download: Download, chosen: Chosen, paths: list[str], root: str
    ) -> bool:
        """Write and record a title's download, and return whether a file changed.

        Only the *paths* that lack these bytes are written, inside *root*.
        """
        content = chosen.content
        file_hash = content.facts.content_hash
        for path in paths:
            await owned_thread(media_files.validate_target, path, root)
        written = False
        files: list[StoredFile] = []
        for path in paths:
            stored = await owned_thread(media_files.identical_file, path, file_hash)
            if stored is None:
                written = True
                stored = await media_files.write_file_async(
                    path, content.data, root, file_hash=file_hash
                )
            files.append(stored)
        async with self._database.write_session() as session:
            item = await session.get(MediaItem, download.target.media_item_id)
            if item is None:
                raise TargetGoneError
            await _record_file(
                session, item, download.target, chosen, files[0].holding(content.facts)
            )
            await auto_unmonitor_completed(session, item)
        # The title shows the file before clients drop the preview of the choice.
        await emit_library_item_upserted(
            stored_id(item), self._publisher, database=self._database
        )
        self._queue.end(download, DownloadStatus.COMPLETED, unchanged=not written)
        return written

    async def _run_collection(self, download: Download, collection_id: int) -> None:
        """Fetch a collection's art or theme, and send it to the server copies."""
        target = download.target
        themes = target.asset is ServerAsset.THEME
        async with self._database.read_session() as session:
            row = await session.get(MediaCollection, collection_id)
            if row is None:
                raise TargetGoneError
            found_by = (
                await theme_found_by(session, row, target.source) if themes else None
            )
        if themes:
            chosen = await self.theme_handler.fetch(
                target.source, partial(self._progress, download), found_by=found_by
            )
        else:
            chosen = await self._fetch_collection_art(
                collection_id,
                ArtType(target.asset),
                SaveCollectionArtRequest(
                    url=None if target.uploaded else target.source,
                    upload_hash=target.source if target.uploaded else None,
                    poster_style=target.poster_style,
                ),
            )

        async def store() -> None:
            await self._delivery.send(collection_id, target.asset, chosen)
            self._queue.end(download, DownloadStatus.COMPLETED)

        async with (
            nullcontext() if themes else self._asset_locks.acquire(COLLECTIONS_LOCK),
            self._asset_locks.acquire(target.lock_key),
        ):
            await finish(store())


async def _record_file(
    session: AsyncSession,
    item: MediaItem,
    target: JobTarget,
    chosen: Chosen,
    file: FileFacts,
) -> None:
    """Record the choice a download came from, and the *file* it was written to.

    Raises:
        TargetGoneError: When the season is gone.
    """
    owner = (
        item
        if target.season_id is None
        else await SeasonRepository(session).get_for_item(
            target.season_id, stored_id(item)
        )
    )
    if owner is None:
        raise TargetGoneError
    chosen.select(owner)
    # A media server's image is no selection's content, only the file there.
    selected = selection(read_asset(owner, target.asset)) is not None
    record = record_written if selected else record_file
    record(owner, target.asset, file)
    session.add(owner)
