"""Artwork download handling."""

lazy from collections.abc import Collection
lazy from urllib.parse import urlsplit

lazy import httpx2

lazy from ...config import Settings
lazy from ...db.models.download_job import DownloadJob
lazy from ...db.models.media_item import MediaItem
lazy from ...db.models.season import Season
lazy from ...db.session import Database
lazy from ...domain import ServerType
lazy from ...integrations.proxy import ProxyClientManager
lazy from ...media_servers.registry import ProviderRegistry
lazy from ...repositories.seasons import SeasonRepository
lazy from ...utils.art_urls import PublicArtUrl, public_art_url
lazy from ...utils.image import UnsupportedImageFormatError
lazy from ...utils.image_fetch import (
    RATE_LIMIT_RETRIES,
    RemoteImageError,
    fetch_image,
)
lazy from ...utils.progress import ProgressCallback, StepProgress
lazy from ...utils.security import remove_sensitive_url_params
lazy from ...utils.ssrf import is_private_url
lazy from ...utils.threads import owned_thread
lazy from ..image_workers import ImageWorkers
lazy from ..storage.assets import AssetStorage, require_folder_path
lazy from ..storage.image_cache import ImageCache
lazy from ..themes.youtube_resolver import DownloadError
lazy from .results import DownloadedArt, DownloadTarget, PreparedDownload


class DownloadArtHandler:
    """Fetch remote artwork, write local files, and update normalized assets."""

    def __init__(
        self,
        *,
        provider_registry: ProviderRegistry,
        asset_storage: AssetStorage,
        image_cache: ImageCache,
        image_workers: ImageWorkers,
        image_clients: ProxyClientManager,
        app_config: Settings,
        database: Database,
    ) -> None:
        self._app_config = app_config
        self._database = database
        self.provider_registry = provider_registry
        self.asset_storage = asset_storage
        self._image_cache = image_cache
        self.image_workers = image_workers
        self._image_clients = image_clients

    async def _fetch_source_image(
        self,
        target_url: str,
        *,
        trusted_media_server: bool,
        progress: StepProgress,
    ) -> bytes:
        """Download the chosen artwork, reporting the bytes as they arrive.

        Raises:
            DownloadError: When the URL is private, or the fetch fails.
        """
        if not trusted_media_server and await is_private_url(target_url):
            raise DownloadError(
                "Download blocked: target URL resolves to a private address"
            )

        server = self.provider_registry.for_url(target_url)
        headers = {} if server is None else server.get_download_headers(target_url)
        await progress.enter("downloading")
        try:
            fetched = await fetch_image(
                target_url,
                await self._image_clients.get_client(target_url),
                allow_private=trusted_media_server,
                headers=headers,
                on_progress=progress.report_bytes,
                # ART_DOWNLOAD_WORKERS bounds the art lane; an Assets art run's
                # comparisons must not hold its downloads back.
                transfer_slots=None,
                rate_limit_retries=RATE_LIMIT_RETRIES,
            )
        except RemoteImageError as exc:
            raise DownloadError(str(exc)) from exc
        except httpx2.HTTPError as exc:
            if server is not None and server.health.current.down:
                raise DownloadError(server.health.current.message) from exc
            detail = str(exc) or type(exc).__name__
            raise DownloadError(
                f"Could not reach {urlsplit(target_url).hostname}: {detail}"
            ) from exc
        return fetched.data

    async def _uploaded_image(self, upload_hash: str, progress: StepProgress) -> bytes:
        """Read an uploaded image back from the image cache.

        Raises:
            DownloadError: When the cache no longer keeps the upload.
        """
        await progress.enter("downloading")
        original = await self._image_cache.original(upload_hash)
        if original is None:
            raise DownloadError("The uploaded image is no longer kept; upload it again")
        return await owned_thread(original.path.read_bytes)

    async def _season(self, job: DownloadJob, item: MediaItem) -> Season | None:
        """Return the season a season poster belongs to.

        Raises:
            DownloadError: When the job names a season that is not the item's.
        """
        if job.art_type is None or not job.art_type.owned_by_season:
            return None
        async with self._database.read_session() as session:
            owner = await SeasonRepository(session).art_owner(
                item, job.art_type, job.season_id
            )
        if not isinstance(owner, Season):
            raise DownloadError("Season not found")
        return owner

    async def target(
        self,
        job: DownloadJob,
        item: MediaItem,
        prepared: PreparedDownload,
        naming: Collection[ServerType],
    ) -> DownloadTarget:
        """Return where *prepared* goes for the item and season as they are now.

        *naming* are the kinds of server holding the item, whose file names it
        is written under.

        Raises:
            DownloadError: When the item has no folder or the season is gone.
        """
        if not job.art_type or not prepared.extension:
            raise DownloadError("No art type specified")
        folder_path = require_folder_path(item)
        season = await self._season(job, item)
        paths = await owned_thread(
            self.asset_storage.resolve_art_paths,
            folder_path=folder_path,
            art_type=job.art_type,
            ext=prepared.extension,
            season_folder_path=season.folder_path if season else None,
            season_num=season.season_num if season else None,
            naming=naming,
        )
        return DownloadTarget(paths=tuple(paths), trusted_root=folder_path)

    async def download(
        self,
        job: DownloadJob,
        item: MediaItem,
        progress_cb: ProgressCallback,
    ) -> PreparedDownload:
        """Fetch and validate artwork without modifying the destination.

        Nothing here writes to the database: the caller records the result in
        a transaction of its own once the slow part is over. The image is kept
        in the image cache, which no job result depends on.

        Raises:
            DownloadError: When the job is incomplete or the download fails.
        """
        if not job.art_type:
            raise DownloadError("No art type specified")
        require_folder_path(item)
        art_type = job.art_type
        season = await self._season(job, item)
        progress = StepProgress(progress_cb, ("downloading", "hashing", "writing"))
        url: PublicArtUrl | None = None
        if job.upload_hash:
            image_data = await self._uploaded_image(job.upload_hash, progress)
        elif job.target_url:
            target_url = remove_sensitive_url_params(job.target_url)
            trusted_media_server = self._app_config.is_trusted_media_server_url(
                target_url
            )
            image_data = await self._fetch_source_image(
                target_url,
                trusted_media_server=trusted_media_server,
                progress=progress,
            )
            url = await public_art_url(
                target_url,
                fetched_publicly=not trusted_media_server,
                app_config=self._app_config,
            )
        else:
            raise DownloadError("No artwork source specified")
        await progress.enter("hashing")
        phash = await self.image_workers.compute_from_bytes(image_data)

        await progress.enter("writing")
        # Kept before anything is written beside the media, so the slot that
        # records this image never lacks its cached copy.
        try:
            original = await self._image_cache.store_original(image_data)
            await self._image_cache.thumb(original)
        except UnsupportedImageFormatError as exc:
            raise DownloadError(str(exc)) from exc
        return PreparedDownload(
            data=image_data,
            file_hash=original.file_hash,
            extension=original.extension,
            result=DownloadedArt(
                art_type=art_type,
                season_id=season.id if season else None,
                url=url,
                upload_hash=job.upload_hash,
                fingerprint=phash,
                width=original.width or None,
                height=original.height or None,
            ),
        )
