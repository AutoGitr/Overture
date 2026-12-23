"""A collection's theme: its status, queuing a new one and removing it."""

lazy from collections.abc import Collection, Sequence

lazy from overture.db.ledger import (
    Destination,
    Evidence,
    clear_selection,
    observe,
    read_asset,
    record_file,
    select_theme,
)
lazy from overture.db.models.media_collection import MediaCollection
lazy from overture.domain import AssetScope, ServerAsset, ThemeIdSource
lazy from overture.schemas.assets import AssetRead
lazy from overture.schemas.collections import (
    DeleteCollectionThemeResponse,
    SetCollectionThemeRequest,
    SetCollectionThemeResponse,
)
lazy from overture.schemas.common import Status
lazy from overture.schemas.removal import AssetRemoval
lazy from overture.services.asset_reads import asset_read
lazy from overture.services.collections.access import CollectionAccess
lazy from overture.services.downloads.collection_theme import (
    ThemeFolder,
    collection_theme_unavailable,
    collection_themes_unavailable,
    theme_folders,
    theme_found_by,
)
lazy from overture.services.downloads.queue import DownloadQueue, JobTarget
lazy from overture.services.removal import AssetRemover
lazy from overture.services.servers.identity import ServerCopy
lazy from overture.utils.errors import ConflictError
lazy from overture.utils.time import utc_now


class CollectionThemes:
    """Queue, report and remove the themes of managed collections."""

    def __init__(
        self,
        *,
        access: CollectionAccess,
        downloads: DownloadQueue,
        remover: AssetRemover,
    ) -> None:
        self._remover = remover
        self._access = access
        self._downloads = downloads

    def unavailable(self) -> str | None:
        """Why no configured server can take collection themes, if none can."""
        return collection_themes_unavailable(
            self._access.provider_registry.collection_providers()
        )

    async def status(self, collection_id: int) -> AssetRead:
        """Return the current theme status for a collection."""
        async with self._access.database.read_session() as session:
            row = await self._access.require(session, collection_id)
        return asset_read(read_asset(row, ServerAsset.THEME))

    async def queue(
        self, collection_id: int, body: SetCollectionThemeRequest
    ) -> SetCollectionThemeResponse:
        """Queue a YouTube track to become the theme of a collection.

        An inactive collection has no server copy to hold it, so the choice is
        kept and the sync that puts the collection back downloads it.
        """
        reason = self.unavailable()
        if reason is not None:
            raise ConflictError(reason)
        async with self._access.database.read_session() as session:
            row = await self._access.require_managed(session, collection_id)
        theme = asset_read(read_asset(row, ServerAsset.THEME))
        if not row.copies:
            return await self._keep(collection_id, body.youtube_id)
        target = JobTarget.collection_theme(collection_id, row.title, body.youtube_id)
        async with self._access.asset_locks.acquire(target.slot.lock_key):
            reason = await collection_theme_unavailable(
                row, provider_registry=self._access.provider_registry
            )
            if reason:
                raise ConflictError(reason)
            async with self._access.database.write_session() as session:
                await self._access.require(session, collection_id)
                job_id = (await self._downloads.queue_job(session, target)).job_id
        await self._downloads.committed(session)
        return SetCollectionThemeResponse(job_id=job_id, theme=theme)

    async def _keep(
        self, collection_id: int, youtube_id: str
    ) -> SetCollectionThemeResponse:
        """Record the theme an inactive collection gets once it is on the server."""
        scope = AssetScope(collection_id=collection_id)
        async with (
            self._access.asset_locks.acquire(scope.lock_key),
            self._access.database.write_session() as db,
        ):
            row = await self._access.require_managed(db, collection_id)
            theme = asset_read(
                select_theme(
                    row,
                    youtube_id,
                    source=ThemeIdSource.SELECTION,
                    title=None,
                    duration=None,
                    found_by=await theme_found_by(db, row, youtube_id),
                )
            )
            row.updated_at = utc_now()
            db.add(row)
            await self._downloads.cancel_assets(db, scope)
        await self._downloads.committed(db)
        await self._access.updated(collection_id, titles=False)
        return SetCollectionThemeResponse(job_id=None, theme=theme)

    async def remove(
        self, collection_id: int, removal: AssetRemoval
    ) -> DeleteCollectionThemeResponse:
        """Forget a collection's theme, delete the server's copy or its file.

        Plex keeps the themes uploaded to it; Jellyfin plays the file in the
        collection's folder.

        Raises:
            ConflictError: When the server keeps no theme that way.
        """
        async with self._access.database.read_session() as session:
            row = await self._access.require_managed(session, collection_id)
        async with self._access.asset_locks.acquire(
            AssetScope(collection_id=collection_id).lock_key
        ):
            files: list[ThemeFolder] = []
            uploads: set[tuple[int, str]] = set()
            forget = False
            try:
                # Overture's own files go first, as for a title's theme.
                if removal.delete_file:
                    await self._delete_files(row, files)
                if removal.delete_from_server:
                    await self._remover.delete_collection_theme(row, uploads)
                forget = removal.forget
            finally:
                # What is deleted is gone, whatever failed after it.
                theme = await self._record_removal(
                    collection_id, files, uploads, forget=forget
                )
        return DeleteCollectionThemeResponse(status=Status.OK, theme=theme)

    async def _record_removal(
        self,
        collection_id: int,
        files: Sequence[ThemeFolder],
        uploads: Collection[tuple[int, str]],
        *,
        forget: bool,
    ) -> AssetRead:
        """Record the theme gone from *files* and from the copies in *uploads*.

        *uploads* names each by its server ID and server item ID. With *forget*
        the collection's choice of theme goes too.
        """
        now = utc_now()
        async with self._access.database.write_session() as db:
            row = await self._access.require_managed(db, collection_id)
            if forget:
                clear_selection(row, ServerAsset.THEME)
                await self._downloads.cancel_assets(
                    db, AssetScope(collection_id=collection_id)
                )
            for server_id, server_item_id in uploads:
                observe(
                    row,
                    ServerAsset.THEME,
                    Destination(server_id, server_item_id),
                    Evidence.DIFFERENT,
                    ref=None,
                    at=now,
                )
            for folder in files:
                record_file(
                    row, ServerAsset.THEME, None, destination=folder.destination, at=now
                )
            row.updated_at = now
            db.add(row)
            theme = asset_read(read_asset(row, ServerAsset.THEME))
        await self._downloads.committed(db)
        for folder in files:
            copy = ServerCopy(folder.provider, folder.part.copy_id)
            await copy.refresh(row.title, unlock=())
        await self._access.updated(collection_id, titles=False)
        return theme

    async def _delete_files(
        self, row: MediaCollection, deleted: list[ThemeFolder]
    ) -> None:
        """Delete the theme file in each Jellyfin server's folder for the collection.

        *deleted* receives each folder that had one as it goes.

        Raises:
            ConflictError: When a server's folder cannot be used.
        """
        for folder in await theme_folders(row, self._access.provider_registry):
            root = folder.provider.server.collections_path
            if root is not None and await self._remover.delete_collection_theme_file(
                folder.path, root
            ):
                deleted.append(folder)
