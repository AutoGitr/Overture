"""Fetching the artwork a download brings."""

lazy from collections.abc import Collection
lazy from functools import partial

lazy from overture.config import Settings
lazy from overture.db.ledger import clear_selection, select_art, select_upload
lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.session import Database
lazy from overture.db.stored import stored_id
lazy from overture.domain import ArtType, ServerType
lazy from overture.repositories.seasons import SeasonRepository
lazy from overture.services.downloads.queue import JobTarget, TargetGoneError
lazy from overture.services.servers.images import RemoteImages
lazy from overture.services.storage.assets import AssetStorage, require_folder_path
lazy from overture.services.storage.content import Chosen
lazy from overture.services.storage.image_cache import ImageCache
lazy from overture.utils.art_urls import public_art_url
lazy from overture.utils.progress import ProgressCallback, StepProgress
lazy from overture.utils.security import remove_sensitive_url_params
lazy from overture.utils.threads import owned_thread


class DownloadArtHandler:
    """Fetch the artwork chosen for titles and seasons, and say where it goes."""

    def __init__(
        self,
        *,
        asset_storage: AssetStorage,
        image_cache: ImageCache,
        images: RemoteImages,
        app_config: Settings,
        database: Database,
    ) -> None:
        self._app_config = app_config
        self._database = database
        self.asset_storage = asset_storage
        self._image_cache = image_cache
        self._images = images

    async def paths(
        self,
        target: JobTarget,
        item: MediaItem,
        extension: str,
        naming: Collection[ServerType],
    ) -> list[str]:
        """Return each file an image goes to, for the title and season as they are.

        *naming* are the kinds of server holding the title, whose file names it
        is written under; the first is the one recorded.

        Raises:
            ConflictError: When the title has no folder.
            TargetGoneError: When the season is gone.
        """
        season = None
        if target.season_id is not None:
            async with self._database.read_session() as session:
                season = await SeasonRepository(session).get_for_item(
                    target.season_id, stored_id(item)
                )
            if season is None:
                raise TargetGoneError
        return await owned_thread(
            self.asset_storage.resolve_art_paths,
            folder_path=require_folder_path(item),
            art_type=ArtType(target.asset),
            ext=extension,
            season_folder_path=season.folder_path if season else None,
            season_num=season.season_num if season else None,
            naming=naming,
        )

    async def fetch(self, target: JobTarget, progress_cb: ProgressCallback) -> Chosen:
        """Fetch the artwork of *target*, and keep it in the image cache.

        A media server's image has no link to record, so it leaves the slot
        without a selection: the old one names other art.

        Raises:
            OvertureError: When it cannot be fetched, or an upload is no longer
                kept.
        """
        progress = StepProgress(progress_cb, ("downloading", "hashing", "writing"))
        await progress.enter("downloading")
        kind = target.asset
        if target.uploaded:
            content = await self._image_cache.read(target.source)
            select = partial(select_upload, kind=kind, upload_hash=target.source)
        else:
            link = remove_sensitive_url_params(target.source)
            image = await self._images.fetch(
                link,
                wait=True,
                on_progress=progress.report_bytes,
                # ART_DOWNLOAD_WORKERS bounds the art lane; an Assets art run's
                # comparisons must not hold its downloads back.
                transfer_slots=None,
            )
            await progress.enter("hashing")
            # Kept before anything is written beside the media, so the slot
            # that records this image never lacks its cached copy.
            content = await self._image_cache.keep(image.data)
            url = await public_art_url(
                link,
                fetched_publicly=not self._app_config.is_trusted_media_server_url(link),
                app_config=self._app_config,
            )
            select = (
                partial(clear_selection, kind=kind)
                if url is None
                else partial(select_art, kind=kind, url=url)
            )
        await progress.enter("writing")
        return Chosen(content, select)
