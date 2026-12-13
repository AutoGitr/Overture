"""Theme route-facing service operations."""

lazy import logging

lazy from sqlmodel.ext.asyncio.session import AsyncSession

lazy from overture import protocols
lazy from overture.db.ledger import clear_selection, record_file, select_theme
lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.models.settings import get_app_settings
lazy from overture.db.session import Database
lazy from overture.domain import AssetScope, JobType, ServerAsset, ThemeIdSource
lazy from overture.schemas.common import SaveSelectionResponse, Status, StatusResponse
lazy from overture.schemas.library import ItemSelectionResponse
lazy from overture.schemas.removal import AssetRemoval
lazy from overture.schemas.themes import (
    MAX_SEARCH_RESULTS,
    SearchRequest,
    ThemeSearchResponse,
    ThemeSearchResult,
)
lazy from overture.services.downloads.queue import JobTarget, QueuedJob
lazy from overture.services.downloads.service import DownloadService
lazy from overture.services.library.completion import auto_unmonitor_completed
lazy from overture.services.library.items import (
    emit_library_item_upserted,
    library_item_read,
    require_item,
)
lazy from overture.services.local_assets.theme import refresh_theme
lazy from overture.services.removal import AssetRemover
lazy from overture.services.storage.assets import AssetStorage, FolderListing
lazy from overture.services.themes.youtube_resolver import YouTubeResolver
lazy from overture.utils.errors import NotFoundError, UpstreamError
lazy from overture.utils.time import utc_now

logger = logging.getLogger(__name__)


class ThemesService:
    """Domain service managing YouTube theme search, download, and clearance."""

    def __init__(
        self,
        *,
        database: Database,
        asset_storage: AssetStorage,
        downloads: DownloadService,
        publisher: protocols.EventPublisher,
        youtube_resolver: YouTubeResolver,
        remover: AssetRemover,
    ) -> None:
        self._remover = remover
        self._database = database
        self._asset_storage = asset_storage
        self._downloads = downloads
        self._publisher = publisher
        self._youtube = youtube_resolver

    async def search(
        self,
        body: SearchRequest,
    ) -> ThemeSearchResponse:
        """Search YouTube for theme music within the duration limits.

        A search reads as many videos as one search may, so the limits leave
        up to ``limit`` results however many of the first they reject.
        """
        async with self._database.read_session() as db:
            app_settings = await get_app_settings(db)
        min_duration = app_settings.min_duration_seconds
        max_duration = app_settings.max_duration_seconds

        results = await self._youtube.search(
            body.query, MAX_SEARCH_RESULTS, body.video_ids, wait=False
        )
        explicit_ids = set(body.video_ids)
        filtered = [
            result
            for result in results
            if result.id in explicit_ids
            or min_duration <= (result.duration or 0) <= max_duration
        ]
        # Videos asked for by ID are always kept; the limit counts found ones.
        found = [result for result in filtered if result.id not in explicit_ids]
        kept = {result.id for result in found[: body.limit]} | explicit_ids
        return ThemeSearchResponse(
            results=[result for result in filtered if result.id in kept]
        )

    async def video_metadata(self, youtube_id: str) -> ThemeSearchResult | None:
        """Return the video's title and duration, or ``None`` when unavailable.

        Only a selection without a download needs this, and a missing title
        must not refuse the selection.
        """
        try:
            results = await self._youtube.search("", 1, [youtube_id], wait=False)
        except UpstreamError as exc:
            logger.warning("YouTube metadata lookup failed: %s", exc)
            return None
        return next((result for result in results if result.id == youtube_id), None)

    async def record_selection(
        self,
        db: AsyncSession,
        item: MediaItem,
        youtube_id: str,
        metadata: ThemeSearchResult | None,
    ) -> QueuedJob | None:
        """Record the choice; return its download job, if it needs one.

        An item with a local folder records the theme once its download lands.
        One without a folder downloads nothing, so the choice is recorded now
        with *metadata*.
        """
        if item.folder_path is None:
            select_theme(
                item,
                youtube_id,
                source=ThemeIdSource.SELECTION,
                title=metadata.title if metadata else None,
                duration=metadata.duration if metadata else None,
            )
            db.add(item)
            await auto_unmonitor_completed(db, item)
            return None
        if item.id is None:
            raise RuntimeError("A stored item needs its ID to queue downloads")
        return await self._downloads.queue_job(db, JobTarget.theme(item.id, youtube_id))

    async def select(self, item_id: int, youtube_id: str) -> ItemSelectionResponse:
        """Create or reuse a theme download job, or record a bare selection."""
        async with self._database.read_session() as db:
            files = (await require_item(db, item_id)).folder_path is not None
        metadata = None if files else await self.video_metadata(youtube_id)

        async with (
            self._asset_storage.asset_locks.acquire(item_id),
            self._database.write_session() as db,
        ):
            item = await require_item(db, item_id)
            queued = await self.record_selection(db, item, youtube_id, metadata)

        await self._downloads.committed(db)
        # A queued download records the theme once it finishes; until then the
        # item is unchanged and nothing is announced.
        read = (
            await library_item_read(item_id, database=self._database)
            if queued is not None
            else await emit_library_item_upserted(
                item_id, "themes.select", self._publisher, database=self._database
            )
        )
        if read is None:
            raise NotFoundError("Item not found")
        return ItemSelectionResponse(
            selection=SaveSelectionResponse.of(queued), item=read
        )

    async def remove(self, item_id: int, removal: AssetRemoval) -> StatusResponse:
        """Forget an item's theme, delete its local file or the server's copy."""
        async with self._asset_storage.asset_locks.acquire(item_id):
            async with self._database.read_session() as db:
                item = await require_item(db, item_id)
            # Overture's own file goes first, as a server deleting the theme
            # deletes its file too, which one that may only read cannot.
            deleted = (
                removal.delete_file and await self._remover.delete_item_theme_file(item)
            )
            if removal.delete_from_server:
                try:
                    await self._remover.delete_item_theme_on_server(item)
                finally:
                    # Jellyfin and Emby delete a theme song's file with it, even
                    # when they then fail.
                    async with self._database.read_session() as db:
                        item = await require_item(db, item_id)
                    await refresh_theme(
                        item,
                        self._asset_storage,
                        self._database,
                        listing=FolderListing(),
                    )
            async with self._database.write_session() as db:
                item = await require_item(db, item_id)
                if removal.forget:
                    clear_selection(item, ServerAsset.THEME)
                    await self._downloads.cancel_assets(
                        db, AssetScope(item_id, job_type=JobType.THEME)
                    )
                if deleted:
                    record_file(item, ServerAsset.THEME, None, at=utc_now())
                db.add(item)
            await self._downloads.committed(db)
            await self._remover.refresh_item(
                item, {ServerAsset.THEME} if deleted else set()
            )
        await emit_library_item_upserted(
            item_id, "themes.remove", self._publisher, database=self._database
        )
        return StatusResponse(status=Status.CLEARED)
