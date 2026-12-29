"""Sending a collection's artwork and themes to its server copies."""

lazy from dataclasses import dataclass

lazy from overture.db.ledger import (
    Destination,
    FileFacts,
    confirm_delivery,
    read_asset,
    record_content,
    record_file,
)
lazy from overture.db.models.media_collection import MediaCollection
lazy from overture.db.session import Database
lazy from overture.domain import ServerAsset
lazy from overture.media_servers.collections import UploadThemes
lazy from overture.media_servers.registry import ProviderRegistry
lazy from overture.repositories.collections import CollectionRepository
lazy from overture.services.collection_policy.destinations import (
    collection_destinations,
    place_collection,
)
lazy from overture.services.collection_policy.themes import (
    collection_theme_unavailable,
    theme_folder,
    theme_folders,
)
lazy from overture.services.servers.identity import ServerCopy
lazy from overture.services.storage import media_files
lazy from overture.services.storage.collection_folders import inspect_theme_file
lazy from overture.services.storage.content import Chosen, Content
lazy from overture.utils.assets import THEME_FILENAME
lazy from overture.utils.errors import ConflictError, NotFoundError
lazy from overture.utils.threads import owned_thread
lazy from overture.utils.time import utc_now
lazy from overture.ws.events import EventPublisher


@dataclass(frozen=True, slots=True)
class _Delivered:
    """One server copy that took the content: its link or ID there, or its file."""

    destination: Destination
    ref: str | None = None
    file: FileFacts | None = None


class CollectionDelivery:
    """Send content to a collection's server copies, and record who holds it."""

    def __init__(
        self,
        *,
        provider_registry: ProviderRegistry,
        publisher: EventPublisher,
        database: Database,
    ) -> None:
        self._provider_registry = provider_registry
        self._publisher = publisher
        self._database = database

    async def send(self, collection_id: int, kind: ServerAsset, chosen: Chosen) -> None:
        """Send *chosen* to every server copy, then record it and the copies.

        Artwork for an inactive collection, which has no server copy, is only
        recorded; the sync that puts the collection back sends it. The caller
        holds the collection's asset lock.

        Raises:
            ConflictError: When no server can take a theme now.
            OvertureError: When a copy refuses the content. Those that took it
                show or play it, so the choice is recorded, and the next sync
                sends it to the copies it missed.
        """
        async with self._database.read_session() as session:
            row = await CollectionRepository(session).get(collection_id)
        if row is None:
            raise NotFoundError("Collection not found")
        if kind is ServerAsset.THEME:
            if reason := await collection_theme_unavailable(
                row, provider_registry=self._provider_registry
            ):
                raise ConflictError(reason)
            if not row.copies:
                raise ConflictError("The collection is inactive and has no server copy")
        delivered: list[_Delivered] = []
        try:
            await self._send(row, kind, chosen.content, delivered)
        except Exception:
            if delivered:
                await self._record(collection_id, kind, chosen, delivered)
            raise
        await self._record(collection_id, kind, chosen, delivered)

    async def _send(
        self,
        row: MediaCollection,
        kind: ServerAsset,
        content: Content,
        delivered: list[_Delivered],
    ) -> None:
        """Send *content* to each copy; *delivered* receives it once it took it."""
        for destination in collection_destinations(row, kind, self._provider_registry):
            server_id, copy_id = destination.server_copy
            provider = self._provider_registry.get(server_id)
            themes = provider.collections.themes
            if kind.art_type is not None:
                await provider.collections.upload_art(
                    copy_id, kind.art_type, content.data, content.media_type
                )
                ref = await provider.current_image_url(copy_id, kind.art_type)
                delivered.append(_Delivered(destination, ref))
            elif isinstance(themes, UploadThemes):
                ref = await themes.upload(copy_id, content.data)
                delivered.append(_Delivered(destination, ref))
            else:
                folder = await theme_folder(row, destination, provider)
                stored = await media_files.write_file_async(
                    str(folder.path / THEME_FILENAME), content.data, str(folder.path)
                )
                file = stored.holding(content.facts)
                delivered.append(_Delivered(destination, file=file))
                copy = ServerCopy(provider, folder.part.copy_id)
                await copy.refresh(row.title, unlock=())

    async def _record(
        self,
        collection_id: int,
        kind: ServerAsset,
        chosen: Chosen,
        delivered: list[_Delivered],
    ) -> None:
        """Record the choice, and each copy in *delivered* holding its content."""
        async with self._database.write_session() as session:
            row = await CollectionRepository(session).get(collection_id)
            if row is None:
                raise NotFoundError("Collection not found")
            chosen.select(row)
            record_content(row, kind, chosen.content.facts)
            now = utc_now()
            place_collection(row, self._provider_registry)
            for copy in delivered:
                if copy.file is not None:
                    record_file(
                        row,
                        kind,
                        copy.file,
                        destination=copy.destination,
                    )
                else:
                    confirm_delivery(row, kind, copy.destination, ref=copy.ref)
            row.updated_at = now
            session.add(row)
        self._publisher.publish(
            "collection.updated", {"collection_id": collection_id, "titles": False}
        )

    async def held_theme(self, row: MediaCollection) -> bytes | None:
        """Read the recorded theme back from a server's folder that still has it.

        Raises:
            ConflictError: When a server's folder cannot be used.
        """
        content_hash = read_asset(row, ServerAsset.THEME).content_hash
        for folder in await theme_folders(row, self._provider_registry):
            facts = await owned_thread(inspect_theme_file, folder.path)
            if facts is not None and facts.file_hash == content_hash:
                return await owned_thread((folder.path / THEME_FILENAME).read_bytes)
        return None
