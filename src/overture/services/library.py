"""The library's titles and seasons, as views read them."""

lazy import logging
lazy import math
lazy from contextlib import AsyncExitStack
lazy from pathlib import Path

lazy from overture.db.ledger import local_file, read_asset
lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.models.season import Season
lazy from overture.db.session import Database
lazy from overture.db.stored import stored_id
lazy from overture.domain import (
    ArtType,
    AssetScope,
    ImageSize,
    JobType,
    MediaType,
    ServerAsset,
    media_sort_key,
)
lazy from overture.integrations.proxy import ProxyClientManager
lazy from overture.media_servers.registry import ProviderRegistry
lazy from overture.repositories.copies import CopyRepository
lazy from overture.repositories.libraries import LibraryRepository
lazy from overture.repositories.media_items import MediaItemRepository
lazy from overture.repositories.records import RecordRepository
lazy from overture.repositories.seasons import SeasonRepository
lazy from overture.repositories.terms import TermRepository
lazy from overture.schemas.common import MonitoredResponse
lazy from overture.schemas.library import (
    BulkItemOperation,
    BulkItemOperationResult,
    FolderRootsResponse,
    LibrarySectionRead,
    MediaItemListResponse,
    MediaItemRead,
    SeasonRead,
    folder_roots_response,
)
lazy from overture.schemas.records import DatabaseRecord
lazy from overture.services.art.service import ArtService
lazy from overture.services.downloads.queue import DownloadQueue
lazy from overture.services.items.library import (
    emit_library_item_removed,
    emit_library_item_upserted,
    list_library_summaries,
    media_item_reads_with_catalog_status,
    require_item,
)
lazy from overture.services.items.reads import season_read_from_model
lazy from overture.services.records import database_record
lazy from overture.services.removal import AssetRemover
lazy from overture.services.served import ServedBytes, ServedFile
lazy from overture.services.servers.identity import resolve_lead_owner
lazy from overture.services.servers.images import proxy_provider_image
lazy from overture.services.storage.assets import (
    AssetStorage,
    require_folder_path,
)
lazy from overture.services.storage.image_cache import CachedOriginal, ImageCache
lazy from overture.services.storage.media_files import PathTraversalError
lazy from overture.services.storage.served_images import cached_image
lazy from overture.services.themes import ThemesService
lazy from overture.utils.cache import AsyncMemoizer
lazy from overture.utils.errors import InvalidRequestError, NotFoundError
lazy from overture.utils.failures import Failure, attempt
lazy from overture.utils.image import UnsupportedImageFormatError
lazy from overture.utils.security import sanitise_error
lazy from overture.utils.threads import owned_thread
lazy from overture.ws.events import EventPublisher

logger = logging.getLogger(__name__)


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
        proxy_clients: ProxyClientManager,
        art: ArtService,
        themes: ThemesService,
        remover: AssetRemover,
    ) -> None:
        self._art = art
        self._themes = themes
        self._remover = remover
        self._downloads = downloads
        self._database = database
        self._publisher = publisher
        self._storage = asset_storage
        self._image_cache = image_cache
        self._provider_registry = provider_registry
        self._proxy_clients = proxy_clients
        #: The encoded list for each media type filter, at the latest commit.
        self._listings: AsyncMemoizer[tuple[MediaType | None, int]] = AsyncMemoizer(
            maxsize=len(MediaType) + 1, ttl_seconds=math.inf
        )

    async def proxy_item_provider_art(
        self, item_id: int, art_type: ArtType, size: ImageSize | None
    ) -> ServedBytes:
        """Proxy the lead server's current poster or background for an item."""
        if art_type.owned_by_season:
            raise InvalidRequestError("An item has no season artwork")
        # Shown for every title in view, so a title no sync found is not looked up.
        return await self._proxy_lead_art(item_id, art_type, None, size, discover=False)

    async def proxy_season_provider_art(
        self, season_id: int, size: ImageSize | None
    ) -> ServedBytes:
        """Proxy the lead server's current poster for a season."""
        async with self._database.read_session() as db:
            season = await db.get(Season, season_id)
            if not season:
                raise NotFoundError("Season or server ID not found")
            item_id = season.media_item_id
        return await self._proxy_lead_art(
            item_id, ArtType.SEASON_POSTER, season_id, size
        )

    async def _proxy_lead_art(
        self,
        item_id: int,
        art_type: ArtType,
        season_id: int | None,
        size: ImageSize | None,
        *,
        discover: bool = True,
    ) -> ServedBytes:
        owner = await resolve_lead_owner(
            item_id,
            art_type,
            season_id,
            database=self._database,
            provider_registry=self._provider_registry,
            discover=discover,
        )
        if owner is None:
            raise NotFoundError("No media server holds it")
        request = await owner.provider.build_provider_art_request(
            owner.server_item_id, art_type, size
        )
        return await proxy_provider_image(request, proxy_clients=self._proxy_clients)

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
            return folder_roots_response(await MediaItemRepository(db).folder_roots())

    async def list_items(self, *, media_type: MediaType | None = None) -> ServedBytes:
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
            MediaItemListResponse(items=items, total=len(items))
            .model_dump_json(by_alias=True)
            .encode()
        )

    async def close(self) -> None:
        """Stop a list being built, before the database closes."""
        await self._listings.close()

    async def get_item(self, item_id: int) -> MediaItemRead:
        """Get a single media item."""
        async with self._database.read_session() as db:
            item = await require_item(db, item_id)
            return (await media_item_reads_with_catalog_status(db, [item]))[0]

    async def item_record(self, item_id: int) -> DatabaseRecord:
        """Return an item's stored rows and what the API derives from them."""
        async with self._database.read_session() as db:
            item = await require_item(db, item_id)
            read = (await media_item_reads_with_catalog_status(db, [item]))[0]
            records = RecordRepository(db)
            stored = await records.rows(MediaItem, item_id)
            libraries = await records.library_names(stored)
            servers = await records.server_names(stored)
            values = await TermRepository(db).values_of(item_id)
        return database_record(
            stored, read, values, libraries=libraries, servers=servers
        )

    async def set_monitored(
        self, item_id: int, *, monitored: bool
    ) -> MonitoredResponse:
        """Set whether an item is monitored."""
        async with self._database.write_session() as db:
            item = await require_item(db, item_id)
            item.monitored = monitored
            db.add(item)

        await emit_library_item_upserted(
            item_id, "library.monitored", self._publisher, database=self._database
        )
        return MonitoredResponse(monitored=monitored)

    async def bulk_operate_items(
        self, body: BulkItemOperation
    ) -> BulkItemOperationResult:
        """Commit the complete target set before publishing one cache update.

        Deleting cancels the affected downloads, under every item's lock as
        deleting one item is, so no download saving meanwhile records into a
        deleted item. Removing artwork or themes goes item by item, under each
        item's lock, as removing one item's does.
        """
        operation = body.operation
        if operation in ("artwork", "themes"):
            return await self._remove_each(body)
        async with AsyncExitStack() as locks:
            if operation == "delete":
                # One order for every caller holding several, so none deadlock.
                for item_id in sorted(set(body.item_ids)):
                    await locks.enter_async_context(
                        self._storage.asset_locks.acquire(item_id)
                    )
            async with self._database.write_session() as db:
                if operation == "delete":
                    await self._downloads.cancel_items(
                        db, body.item_ids, (JobType.ART, JobType.THEME)
                    )
                ids = await MediaItemRepository(db).bulk_operate(
                    body.item_ids, operation
                )
        await self._downloads.committed(db)
        result = BulkItemOperationResult(item_ids=ids, operation=body.operation)
        if ids:
            await self._publisher.broadcast(
                "library.items.changed", result.model_dump(mode="json")
            )
        return result

    async def _remove_each(self, body: BulkItemOperation) -> BulkItemOperationResult:
        """Remove each item's artwork or theme, counting the ones that fail."""
        result = BulkItemOperationResult(item_ids=[], operation=body.operation)
        for item_id in body.item_ids:
            removed = await attempt(
                f"Removing the {body.operation} of item {item_id}",
                self._art.remove(item_id, "art", body.removal)
                if body.operation == "artwork"
                else self._themes.remove(item_id, body.removal),
            )
            if isinstance(removed, Failure):
                result.errors[item_id] = sanitise_error(removed.reason)
            else:
                result.item_ids.append(item_id)
        return result

    async def delete_item(self, item_id: int) -> None:
        """Delete an item completely from the database."""
        async with (
            self._storage.asset_locks.acquire(item_id),
            self._database.write_session() as db,
        ):
            item = await require_item(db, item_id)
            media_type = item.media_type
            await self._downloads.cancel_assets(db, AssetScope(item_id))
            await db.delete(item)

        await self._downloads.committed(db)
        await emit_library_item_removed(
            item_id, media_type, "library.deleted", self._publisher
        )

    async def get_seasons(self, item_id: int) -> list[SeasonRead]:
        """Get a show's tracked seasons."""
        async with self._database.read_session() as db:
            seasons = await SeasonRepository(db).list_tracked_for_item(item_id)
            copies = CopyRepository(db)
            lead = next(iter(await copies.leads_first(item_id)), None)
            on_lead = (
                await copies.season_copies_on(
                    [season.id for season in seasons if season.id is not None],
                    lead.server_id,
                )
                if lead
                else {}
            )
        return [
            season_read_from_model(season, on_lead.get(stored_id(season)))
            for season in seasons
        ]

    @staticmethod
    async def _item_folder(item: MediaItem) -> Path:
        """Return the item's resolved local folder.

        Raises:
            MissingLocalPathError: When the item has no local folder.
        """
        return await owned_thread(Path(require_folder_path(item)).resolve)

    async def _restore_original(
        self,
        owner_id: int,
        art_type: ArtType,
        file_hash: str,
    ) -> CachedOriginal:
        """Keep the asset's file again when the cache has lost its image.

        Raises:
            OvertureError: When the file is gone, or is no longer the image
                the asset records, which the next refresh of the item records.
        """
        async with self._database.read_session() as db:
            if art_type.owned_by_season:
                season = await db.get(Season, owner_id)
                if not season:
                    raise NotFoundError("Not found")
                item = await require_item(db, season.media_item_id)
            else:
                season = None
                item = await require_item(db, owner_id)
        folder = await self._item_folder(item)
        path = await owned_thread(
            self._storage.find_local_art_path, art_type, item=item, season=season
        )
        if path is not None:
            try:
                original = await self._image_cache.import_original(path, folder)
            except FileNotFoundError, PathTraversalError:
                original = None
            except UnsupportedImageFormatError as exc:
                raise InvalidRequestError("Unreadable image file") from exc
            if original is not None and original.file_hash == file_hash:
                return original
        raise NotFoundError("File not found")

    async def _serve_cached_image(
        self,
        owner_id: int,
        art_type: ArtType,
        *,
        file_hash: str | None,
        size: ImageSize | None,
        version: str | None,
    ) -> ServedFile:
        """Serve the local file an asset records from the cache, or its thumbnail."""
        if file_hash is None:
            raise NotFoundError("File not found")
        return await cached_image(
            self._image_cache,
            file_hash,
            restore=lambda: self._restore_original(owner_id, art_type, file_hash),
            size=size,
            current=version == file_hash,
        )

    async def serve_local_season_image(
        self,
        *,
        season_id: int,
        size: ImageSize | None,
        version: str | None,
    ) -> ServedFile:
        """Serve a show season poster from the cache, or its thumbnail."""
        async with self._database.read_session() as db:
            season = await db.get(Season, season_id)
        return await self._serve_cached_image(
            season_id,
            ArtType.SEASON_POSTER,
            file_hash=_local_hash(season, ServerAsset.SEASON_POSTER),
            size=size,
            version=version,
        )

    async def serve_local_image(
        self,
        *,
        item_id: int,
        art_type: ArtType,
        size: ImageSize | None,
        version: str | None,
    ) -> ServedFile:
        """Serve an item's poster or background from the cache, or its thumbnail."""
        if art_type.owned_by_season:
            raise InvalidRequestError("An item has no season artwork")
        async with self._database.read_session() as db:
            item = await db.get(MediaItem, item_id)
        return await self._serve_cached_image(
            item_id,
            art_type,
            file_hash=_local_hash(item, art_type.server_asset),
            size=size,
            version=version,
        )


def _local_hash(owner: MediaItem | Season | None, kind: ServerAsset) -> str | None:
    """Return the hash of the owner's local file of *kind*, if it records one."""
    facts = local_file(read_asset(owner, kind)) if owner is not None else None
    return facts.file_hash if facts else None
