"""The library's titles and seasons, as views read them."""

lazy import math
lazy from contextlib import AsyncExitStack
lazy from pathlib import Path

lazy from overture.db.ledger import local_file, read_asset
lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.session import Database
lazy from overture.db.stored import stored_id
lazy from overture.domain import (
    ArtType,
    ImageSize,
    MediaType,
    media_sort_key,
)
lazy from overture.media_servers.registry import ProviderRegistry
lazy from overture.repositories.copies import CopyRepository
lazy from overture.repositories.libraries import LibraryRepository
lazy from overture.repositories.media_items import MediaItemRepository
lazy from overture.repositories.records import RecordRepository
lazy from overture.repositories.seasons import SeasonRepository
lazy from overture.repositories.terms import TermRepository
lazy from overture.schemas.library import (
    FolderRootsResponse,
    ItemIds,
    ItemsMonitored,
    LibrarySectionRead,
    MediaItemListResponse,
    MediaItemRead,
    SeasonRead,
)
lazy from overture.schemas.records import DatabaseRecord
lazy from overture.services.art.selection import ArtTarget, resolve_art_target
lazy from overture.services.catalog.lookup import find_entry
lazy from overture.services.downloads.queue import DownloadQueue
lazy from overture.services.items.library import (
    library_item_read,
    list_library_summaries,
    media_item_reads_with_catalog_status,
    require_item,
)
lazy from overture.services.items.reads import season_read_from_model
lazy from overture.services.records import database_record
lazy from overture.services.served import ServedBytes, ServedFile
lazy from overture.services.servers.identity import resolve_lead_owner
lazy from overture.services.servers.images import RemoteImages
lazy from overture.services.storage.assets import (
    AssetStorage,
    require_folder_path,
)
lazy from overture.services.storage.image_cache import CachedOriginal, ImageCache
lazy from overture.services.storage.media_files import PathTraversalError
lazy from overture.services.storage.served_images import cached_image
lazy from overture.utils.cache import AsyncMemoizer
lazy from overture.utils.errors import InvalidRequestError, NotFoundError
lazy from overture.utils.threads import owned_thread
lazy from overture.ws.events import EventPublisher


class LibraryService:
    """Consolidated library domain service."""

    def __init__(
        self,
        *,
        database: Database,
        downloads: DownloadQueue,
        publisher: EventPublisher,
        asset_storage: AssetStorage,
        image_cache: ImageCache,
        provider_registry: ProviderRegistry,
        images: RemoteImages,
    ) -> None:
        self._downloads = downloads
        self._database = database
        self._publisher = publisher
        self._storage = asset_storage
        self._image_cache = image_cache
        self._provider_registry = provider_registry
        self._images = images
        #: The encoded list for each media type filter, at the latest commit.
        self._listings: AsyncMemoizer[tuple[MediaType | None, int]] = AsyncMemoizer(
            maxsize=len(MediaType) + 1, ttl_seconds=math.inf
        )

    async def proxy_item_provider_art(
        self,
        item_id: int,
        art_type: ArtType,
        season_id: int | None,
        size: ImageSize | None,
    ) -> ServedBytes:
        """Proxy the art the lead server shows for an item or one of its seasons."""
        if art_type.owned_by_season and season_id is None:
            raise InvalidRequestError("A season poster needs its season_id")
        owner = await resolve_lead_owner(
            item_id,
            art_type,
            season_id,
            database=self._database,
            provider_registry=self._provider_registry,
        )
        if owner is None:
            raise NotFoundError("No media server holds it")
        return await self._images.proxy(
            await owner.provider.item_image_url(owner.server_item_id, art_type, size)
        )

    async def get_libraries(
        self, media_type: MediaType | None
    ) -> list[LibrarySectionRead]:
        """Return the libraries of a media type: movies first, by server, then title.

        Servers come in MEDIA_SERVERS order, the lead first.
        """
        async with self._database.read_session() as db:
            counts = await LibraryRepository(db).counts(media_type)
        order = {
            server_id: index
            for index, server_id in enumerate(self._provider_registry.server_ids())
        }
        return [
            LibrarySectionRead(
                id=library.id,
                title=library.title,
                media_type=library.media_type,
                server_id=library.server_id,
                count=count,
            )
            for library, count in sorted(
                counts,
                key=lambda entry: (
                    media_sort_key(entry[0].media_type, "", "")[0],
                    order.get(entry[0].server_id, len(order)),
                    media_sort_key(entry[0].media_type, entry[0].title, entry[0].id),
                ),
            )
        ]

    async def get_folder_roots(self) -> FolderRootsResponse:
        """Return unique root folder paths derived from media item folders."""
        async with self._database.read_session() as db:
            return FolderRootsResponse(**await MediaItemRepository(db).folder_roots())

    async def list_items(self, *, media_type: MediaType | None) -> ServedBytes:
        """List all visible media items, optionally of one type, as JSON.

        The client filters, searches and sorts the full list itself, so each
        page load asks for all of it: the list is built once while no write
        commits, and requests that arrive meanwhile share that build.
        """
        body = await self._listings.get_or_compute(
            (media_type, self._database.commits), self._encoded_items, media_type
        )
        return ServedBytes(body, "application/json")

    async def _encoded_items(self, media_type: MediaType | None) -> bytes:
        async with self._database.read_session() as db:
            items = await list_library_summaries(db, media_type)
        return (
            MediaItemListResponse(items=items).model_dump_json(by_alias=True).encode()
        )

    async def close(self) -> None:
        """Stop a list being built, before the database closes."""
        await self._listings.close()

    async def get_item(self, item_id: int) -> MediaItemRead:
        """Get a single media item."""
        return await library_item_read(item_id, database=self._database)

    async def item_record(self, item_id: int) -> DatabaseRecord:
        """Return an item's stored rows and what the API derives from them."""
        async with self._database.read_session() as db:
            item = await require_item(db, item_id)
            read = (await media_item_reads_with_catalog_status(db, [item]))[0]
            records = RecordRepository(db)
            stored = await records.rows(MediaItem, item_id)
            libraries = await records.library_names(stored)
            servers = await records.server_names(stored)
            values = (await TermRepository(db).held([item_id])).get(item_id, {})
            catalog = await find_entry(db, item)
        return database_record(
            stored,
            read,
            values,
            libraries=libraries,
            servers=servers,
            catalog=catalog,
        )

    async def set_monitored(self, change: ItemsMonitored) -> ItemsMonitored:
        """Set whether titles are monitored; return those there are."""
        async with self._database.write_session() as db:
            ids = await MediaItemRepository(db).set_monitored(
                change.item_ids, monitored=change.monitored
            )
        stored = ItemsMonitored(item_ids=ids, monitored=change.monitored)
        if ids:
            self._publisher.publish(
                "library.items.monitored", stored.model_dump(mode="json")
            )
        return stored

    async def remove_items(self, items: ItemIds) -> ItemIds:
        """Delete titles with their queued downloads; return those there were.

        Every title's lock is held, so no download saving meanwhile records
        into a deleted one.
        """
        async with AsyncExitStack() as locks:
            # One order for every caller holding several, so none deadlock.
            for item_id in sorted(items.item_ids):
                await locks.enter_async_context(
                    self._storage.asset_locks.acquire(item_id)
                )
            async with self._database.write_session() as db:
                removing = set(items.item_ids)
                self._downloads.cancel(
                    db, lambda target: target.media_item_id in removing
                )
                ids = await MediaItemRepository(db).delete(items.item_ids)
        if ids:
            self._publisher.publish("library.items.removed", {"item_ids": ids})
        return ItemIds(item_ids=ids)

    async def get_seasons(self, item_id: int) -> list[SeasonRead]:
        """Get a show's tracked seasons."""
        async with self._database.read_session() as db:
            seasons = await SeasonRepository(db).of_items([item_id], tracked=True)
            copies = CopyRepository(db)
            lead = next(iter(await copies.leads_first(item_id)), None)
            on_lead = (
                await copies.season_copies_on(
                    [stored_id(season) for season in seasons],
                    lead.server_id,
                )
                if lead
                else {}
            )
        return [
            season_read_from_model(season, on_lead.get(stored_id(season)))
            for season in seasons
        ]

    async def _restore_original(
        self, target: ArtTarget, art_type: ArtType, file_hash: str
    ) -> CachedOriginal:
        """Keep the slot's file again when the cache has lost its image.

        Raises:
            OvertureError: When the file is gone, or is not the image the slot
                records.
        """
        folder = await owned_thread(Path(require_folder_path(target.item)).resolve)
        path = await owned_thread(
            self._storage.find_local_art_path,
            art_type,
            item=target.item,
            season=target.season,
        )
        if path is not None:
            try:
                original = await self._image_cache.import_original(path, folder)
            except FileNotFoundError, PathTraversalError:
                original = None
            if original is not None and original.file_hash == file_hash:
                return original
        raise NotFoundError("File not found")

    async def serve_local_image(
        self,
        item_id: int,
        art_type: ArtType,
        *,
        season_id: int | None,
        size: ImageSize | None,
        version: str | None,
    ) -> ServedFile:
        """Serve the local file a slot records from the cache, or its thumbnail."""
        async with self._database.read_session() as db:
            target = await resolve_art_target(db, item_id, art_type, season_id)
        if target is None:
            raise NotFoundError("File not found")
        file = local_file(read_asset(target.owner, art_type.server_asset))
        if file is None:
            raise NotFoundError("File not found")
        file_hash = file.file_hash
        return await cached_image(
            self._image_cache,
            file_hash,
            restore=lambda: self._restore_original(target, art_type, file_hash),
            size=size,
            current=version == file_hash,
        )
