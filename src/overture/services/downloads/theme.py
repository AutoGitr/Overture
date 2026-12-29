"""Fetching the themes of titles and collections."""

lazy from functools import partial

lazy from overture.db.ledger import content, read_asset, select_theme
lazy from overture.db.models.settings import get_app_settings
lazy from overture.db.session import Database
lazy from overture.domain import ServerAsset, ThemeIdSource, ThemeRunSource
lazy from overture.repositories.collections import CollectionRepository
lazy from overture.services.collection_policy.delivery import CollectionDelivery
lazy from overture.services.collection_policy.locks import collection_lock
lazy from overture.services.downloads.youtube import THEME_EXTENSION, YouTubeResolver
lazy from overture.services.storage.content import Chosen, Content
lazy from overture.utils.errors import ConflictError, NotFoundError
lazy from overture.utils.locks import KeyedLock
lazy from overture.utils.progress import ProgressCallback


class DownloadThemeHandler:
    """Download theme-song audio, and send a collection's again."""

    def __init__(
        self,
        *,
        youtube_resolver: YouTubeResolver,
        delivery: CollectionDelivery,
        asset_locks: KeyedLock[int | str],
        database: Database,
    ) -> None:
        self._database = database
        self._youtube = youtube_resolver
        self._delivery = delivery
        self._asset_locks = asset_locks

    async def fetch(
        self,
        youtube_id: str,
        progress_cb: ProgressCallback | None = None,
        *,
        found_by: ThemeRunSource | None = None,
    ) -> Chosen:
        """Download and transcode *youtube_id*, chosen as a collection's by *found_by*.

        Raises:
            UpstreamError: When the download fails.
        """
        async with self._database.read_session() as session:
            app_settings = await get_app_settings(session)
        theme, title = await self._youtube.download_audio(
            youtube_id=youtube_id,
            min_duration=app_settings.min_duration_seconds,
            max_duration=app_settings.max_duration_seconds,
            progress_callback=progress_cb,
            normalize_loudness=app_settings.normalize_theme_loudness,
        )
        return Chosen(
            theme,
            partial(
                select_theme,
                youtube_id=youtube_id,
                source=ThemeIdSource.DOWNLOAD,
                title=title,
                duration=theme.facts.duration,
                found_by=found_by,
            ),
        )

    async def reupload(self, collection_id: int) -> None:
        """Send every server copy the collection's theme again.

        Its audio is read from a server's folder that still holds it, else its
        video is downloaded again.

        Raises:
            ConflictError: When the collection has no theme to send.
        """
        async with self._asset_locks.acquire(collection_lock(collection_id)):
            async with self._database.read_session() as session:
                row = await CollectionRepository(session).get(collection_id)
            if row is None:
                raise NotFoundError("Collection not found")
            asset = read_asset(row, ServerAsset.THEME)
            facts = content(asset)
            held = None if facts is None else await self._delivery.held_theme(row)
            if facts is not None and held is not None:
                theme = Content(held, facts, THEME_EXTENSION)
            elif asset.youtube_id:
                theme = (await self.fetch(asset.youtube_id)).content
            else:
                raise ConflictError("Overture holds no theme to send to it")
            await self._delivery.send(collection_id, ServerAsset.THEME, Chosen(theme))
