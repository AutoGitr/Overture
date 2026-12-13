"""Store collection themes through the provider's declared capability."""

lazy import logging
lazy from collections.abc import Sequence
lazy from dataclasses import dataclass
lazy from datetime import datetime
lazy from pathlib import Path

lazy from sqlmodel.ext.asyncio.session import AsyncSession

lazy from overture import protocols
lazy from overture.db.ledger import (
    ContentFacts,
    Destination,
    FileFacts,
    confirm_delivery,
    read_asset,
    record_content,
    record_file,
    select_theme,
)
lazy from overture.db.models.download_job import DownloadJob
lazy from overture.db.models.media_collection import CollectionLibrary, MediaCollection
lazy from overture.db.session import Database
lazy from overture.domain import (
    DeliveryChannel,
    ServerAsset,
    ThemeIdSource,
    ThemeRunSource,
)
lazy from overture.media_servers.collections import (
    FolderThemes,
    NoCollectionThemes,
    UploadThemes,
    theme_support,
)
lazy from overture.media_servers.errors import MediaServerError
lazy from overture.media_servers.registry import CollectionProvider, ProviderRegistry
lazy from overture.repositories.catalog import CatalogRepository
lazy from overture.repositories.collections import CollectionRepository
lazy from overture.services.collections.destinations import collection_destinations
lazy from overture.services.collections.theme_files import (
    collection_folder,
    inspect_theme_file,
)
lazy from overture.services.downloads.queue import complete_running_job
lazy from overture.services.downloads.results import DownloadedTheme
lazy from overture.services.downloads.theme import DownloadThemeHandler
lazy from overture.services.storage import media_files
lazy from overture.services.storage.assets import AssetStorage
lazy from overture.services.themes.youtube_resolver import DownloadError
lazy from overture.utils.assets import THEME_FILENAME
lazy from overture.utils.errors import ConflictError, NotFoundError
lazy from overture.utils.hashing import compute_bytes_hash
lazy from overture.utils.threads import owned_thread
lazy from overture.utils.time import utc_now

logger = logging.getLogger(__name__)


def _storage_unavailable(provider: CollectionProvider) -> str | None:
    """Why one server cannot store a collection theme, or ``None`` when it can."""
    themes = theme_support(provider.collections)
    if isinstance(themes, NoCollectionThemes):
        return f"{provider.server.title} does not support collection themes"
    if isinstance(themes, FolderThemes) and provider.server.collections_path is None:
        setting = provider.server.variable("collections_path")
        return f"Set {setting} to store collection themes"
    return None


def collection_themes_unavailable(
    providers: Sequence[CollectionProvider],
) -> str | None:
    """Return why none of the servers *providers* names can store a collection theme."""
    if not providers:
        return "No media server has collections Overture can manage"
    reasons = [_storage_unavailable(provider) for provider in providers]
    return None if None in reasons else reasons[0]


def copy_part(row: MediaCollection, destination: Destination) -> CollectionLibrary:
    """Return the copy of *row* a server-copy destination names."""
    return next(
        part
        for part in row.copies
        if (part.server_id, part.server_item_id) == destination.key
    )


@dataclass(slots=True, frozen=True)
class ThemeFolder:
    """The folder a Jellyfin server keeps one copy of a collection in."""

    destination: Destination
    provider: CollectionProvider
    part: CollectionLibrary
    path: Path


async def theme_folders(
    row: MediaCollection, provider_registry: ProviderRegistry
) -> list[ThemeFolder]:
    """Resolve the trusted folder each Jellyfin server keeps the collection in.

    Raises:
        ConflictError: When a server's folder cannot be used.
    """
    folders: list[ThemeFolder] = []
    for destination in collection_destinations(
        row, ServerAsset.THEME, provider_registry
    ):
        if destination.channel is not DeliveryChannel.FILE:
            continue
        provider = provider_registry.get(destination.server_id or 0)
        part = copy_part(row, destination)
        folder = await owned_thread(
            collection_folder, provider.server, part.server_path
        )
        folders.append(ThemeFolder(destination, provider, part, folder))
    return folders


async def collection_theme_unavailable(
    row: MediaCollection, *, provider_registry: ProviderRegistry
) -> str | None:
    """Check the servers' capability and this collection's mounted folders.

    An inactive collection keeps a chosen theme until a sync puts it back on
    a server, so only the capability applies to it.
    """
    if reason := collection_themes_unavailable(
        provider_registry.collection_providers()
    ):
        return reason
    if not row.copies:
        return None
    if not collection_destinations(row, ServerAsset.THEME, provider_registry):
        return "None of the servers holding the collection can store its theme"
    try:
        await theme_folders(row, provider_registry)
    except ConflictError as exc:
        return str(exc)
    return None


async def _deliver_collection_theme(
    row: MediaCollection,
    audio_bytes: bytes,
    *,
    fingerprint: str | None,
    duration: int | None,
    provider_registry: ProviderRegistry,
) -> list[Delivered]:
    """Send *audio_bytes* to every upload server and BoxSet folder for *row*."""
    delivered: list[Delivered] = []
    for destination in collection_destinations(
        row, ServerAsset.THEME, provider_registry
    ):
        if destination.channel is DeliveryChannel.UPLOAD:
            provider = provider_registry.get(destination.server_id or 0)
            themes = theme_support(provider.collections)
            # Only a server that stores uploaded themes is an upload destination.
            if not isinstance(themes, UploadThemes):
                raise MediaServerError(
                    f"{provider.server.title} does not store uploaded collection themes"
                )
            theme_id = await themes.upload(
                destination.server_item_id or "", audio_bytes
            )
            delivered.append(Delivered(destination, ref=theme_id))
    for folder in await theme_folders(row, provider_registry):
        stored = await media_files.write_file_async(
            str(folder.path / THEME_FILENAME), audio_bytes, str(folder.path)
        )
        delivered.append(
            Delivered(
                folder.destination,
                file=FileFacts(
                    stored.file_hash,
                    stored.mtime_ns,
                    stored.size,
                    fingerprint=fingerprint,
                    duration=duration,
                ),
            )
        )
        # The theme is in place; a server that does not refresh now finds
        # it on its next library scan.
        try:
            await folder.provider.refresh_item(
                folder.part.server_item_id or "", unlock=()
            )
        except MediaServerError as exc:
            logger.warning(
                "Could not refresh %s on %s: %s",
                row.title,
                folder.provider.server.title,
                exc,
            )
    return delivered


async def store_collection_theme(
    job: DownloadJob,
    audio_bytes: bytes,
    downloaded: DownloadedTheme,
    *,
    provider_registry: ProviderRegistry,
    publisher: protocols.EventPublisher,
    database: Database,
) -> None:
    """Send the collection's theme to every server copy, then record it."""
    if job.collection_id is None:
        raise DownloadError("The job names no collection")
    async with database.read_session() as session:
        row = await CollectionRepository(session).get(job.collection_id)
    if row is None:
        raise DownloadError("Collection no longer exists")
    if reason := await collection_theme_unavailable(
        row, provider_registry=provider_registry
    ):
        raise DownloadError(reason)
    if not row.copies:
        raise DownloadError("The collection is inactive and has no server copy")
    delivered = await _deliver_collection_theme(
        row,
        audio_bytes,
        fingerprint=downloaded.fingerprint,
        duration=downloaded.duration,
        provider_registry=provider_registry,
    )
    await record_collection_theme(
        job,
        content=ContentFacts(
            compute_bytes_hash(audio_bytes),
            fingerprint=downloaded.fingerprint,
            duration=downloaded.duration,
        ),
        title=downloaded.title,
        duration=downloaded.duration,
        delivered=delivered,
        publisher=publisher,
        database=database,
    )


async def reupload_collection_theme(
    collection_id: int,
    *,
    theme_handler: DownloadThemeHandler,
    provider_registry: ProviderRegistry,
    asset_storage: AssetStorage,
    publisher: protocols.EventPublisher,
    database: Database,
) -> None:
    """Re-deliver a collection's theme to every server copy and record it delivered.

    Reuses bytes from any intact folder copy matching the asset's recorded
    content hash before falling back to downloading its saved YouTube ID.
    """
    async with asset_storage.asset_locks.acquire(f"collection:{collection_id}"):
        async with database.read_session() as session:
            row = await CollectionRepository(session).get_listed(collection_id)
        if row is None:
            raise NotFoundError("Collection not found")
        if reason := await collection_theme_unavailable(
            row, provider_registry=provider_registry
        ):
            raise DownloadError(reason)
        if not row.copies:
            raise DownloadError("The collection is inactive and has no server copy")
        asset = read_asset(row, ServerAsset.THEME)
        audio_bytes: bytes | None = None
        content: ContentFacts | None = None
        if asset.content_hash is not None:
            for folder in await theme_folders(row, provider_registry):
                facts = await owned_thread(inspect_theme_file, folder.path)
                if facts is not None and facts.file_hash == asset.content_hash:
                    audio_bytes = await owned_thread(
                        (folder.path / THEME_FILENAME).read_bytes
                    )
                    content = ContentFacts(
                        asset.content_hash,
                        fingerprint=asset.fingerprint,
                        duration=asset.duration,
                    )
                    break
        if audio_bytes is None or content is None:
            if not asset.youtube_id:
                raise ConflictError("Overture holds no theme to send to it")
            audio_bytes, downloaded = await theme_handler.download_youtube(
                asset.youtube_id
            )
            content = ContentFacts(
                compute_bytes_hash(audio_bytes),
                fingerprint=downloaded.fingerprint,
                duration=downloaded.duration,
            )
        delivered = await _deliver_collection_theme(
            row,
            audio_bytes,
            fingerprint=content.fingerprint,
            duration=content.duration,
            provider_registry=provider_registry,
        )
        async with database.write_session() as session:
            current = await CollectionRepository(session).get_listed(collection_id)
            if current is None:
                raise NotFoundError("Collection not found")
            now = utc_now()
            record_content(current, ServerAsset.THEME, content)
            _record_delivered(current, delivered, now=now)
            current.updated_at = now
            session.add(current)
    await publisher.broadcast(
        "collection.updated", {"collection_id": collection_id, "titles": False}
    )


@dataclass(frozen=True, slots=True)
class Delivered:
    """One server copy a collection theme reached: its theme ID, or its file."""

    destination: Destination
    ref: str | None = None
    file: FileFacts | None = None


def _record_delivered(
    row: MediaCollection, delivered: Sequence[Delivered], *, now: datetime
) -> None:
    """Record each server delivery against *row*'s theme asset."""
    for each in delivered:
        if each.file is not None:
            record_file(
                row,
                ServerAsset.THEME,
                each.file,
                destination=each.destination,
                at=now,
            )
        else:
            confirm_delivery(
                row, ServerAsset.THEME, each.destination, ref=each.ref, at=now
            )


async def theme_found_by(
    session: AsyncSession, row: MediaCollection, youtube_id: str
) -> ThemeRunSource:
    """Return where a collection's theme video was found: a catalog, else a search."""
    catalog = await CatalogRepository(session).collections_by_tmdb_id(
        {row.tmdb_collection_id} if row.tmdb_collection_id else set()
    )
    entry = catalog.get(row.tmdb_collection_id or 0)
    if entry and youtube_id == entry.youtube_id_themerrdb:
        return ThemeRunSource.THEMERRDB
    if entry and youtube_id == entry.youtube_id_overturedb:
        return ThemeRunSource.OVERTUREDB
    return ThemeRunSource.YOUTUBE_SEARCH


async def record_collection_theme(
    job: DownloadJob,
    *,
    content: ContentFacts,
    title: str | None,
    duration: int | None,
    delivered: Sequence[Delivered],
    publisher: protocols.EventPublisher,
    database: Database,
) -> None:
    """Record a running download's collection theme and the copies it reached."""

    async def _record(session: AsyncSession, now: datetime) -> bool:
        row = await session.get(MediaCollection, job.collection_id)
        if row is None:
            return False
        youtube_id = job.target_url or ""
        select_theme(
            row,
            youtube_id,
            source=ThemeIdSource.DOWNLOAD,
            title=title,
            duration=duration,
            found_by=await theme_found_by(session, row, youtube_id),
        )
        record_content(row, ServerAsset.THEME, content)
        _record_delivered(row, delivered, now=now)
        row.updated_at = now
        session.add(row)
        return True

    if await complete_running_job(database, job, _record):
        await publisher.broadcast(
            "collection.updated", {"collection_id": job.collection_id, "titles": False}
        )
