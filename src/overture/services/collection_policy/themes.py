"""Whether a collection's servers can keep its theme, and where."""

lazy from collections.abc import Sequence
lazy from dataclasses import dataclass
lazy from pathlib import Path

lazy from sqlmodel.ext.asyncio.session import AsyncSession

lazy from overture.db.ledger import Destination
lazy from overture.db.models.media_collection import CollectionLibrary, MediaCollection
lazy from overture.domain import (
    CatalogMediaType,
    DeliveryChannel,
    ServerAsset,
    ThemeRunSource,
)
lazy from overture.media_servers.registry import (
    NO_MEDIA_SERVER,
    Provider,
    ProviderRegistry,
)
lazy from overture.repositories.catalog import CatalogRepository
lazy from overture.services.collection_policy.destinations import (
    collection_destinations,
)
lazy from overture.services.storage.collection_folders import collection_folder
lazy from overture.utils.errors import ConflictError
lazy from overture.utils.threads import owned_thread


def _storage_unavailable(provider: Provider) -> str | None:
    """Why one server cannot store a collection theme, or ``None`` when it can."""
    themes = provider.collections.themes
    if themes is None:
        return f"{provider.server.title} does not support collection themes"
    if themes is DeliveryChannel.FILE and provider.server.collections_path is None:
        setting = provider.server.variable("collections_path")
        return f"Set {setting} to store collection themes"
    return None


def collection_themes_unavailable(
    providers: Sequence[Provider],
) -> str | None:
    """Return why none of the servers *providers* names can store a collection theme."""
    if not providers:
        return NO_MEDIA_SERVER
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
    provider: Provider
    part: CollectionLibrary
    path: Path


async def theme_folder(
    row: MediaCollection, destination: Destination, provider: Provider
) -> ThemeFolder:
    """Resolve the trusted folder *provider*'s server keeps the collection in.

    Raises:
        ConflictError: When the folder cannot be used.
    """
    part = copy_part(row, destination)
    path = await owned_thread(collection_folder, provider.server, part.server_path)
    return ThemeFolder(destination, provider, part, path)


async def theme_folders(
    row: MediaCollection, provider_registry: ProviderRegistry
) -> list[ThemeFolder]:
    """Resolve the folder each Jellyfin server keeps the collection in.

    Raises:
        ConflictError: When a server's folder cannot be used.
    """
    return [
        await theme_folder(
            row, destination, provider_registry.get(destination.server_copy[0])
        )
        for destination in collection_destinations(
            row, ServerAsset.THEME, provider_registry
        )
        if destination.channel is DeliveryChannel.FILE
    ]


async def collection_theme_unavailable(
    row: MediaCollection, *, provider_registry: ProviderRegistry
) -> str | None:
    """Check the servers' capability and this collection's mounted folders.

    An inactive collection keeps a chosen theme until a sync puts it back on
    a server, so only the capability applies to it.
    """
    if reason := collection_themes_unavailable(provider_registry.providers()):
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


async def theme_found_by(
    session: AsyncSession, row: MediaCollection, youtube_id: str
) -> ThemeRunSource:
    """Return where a collection's theme video was found: a catalog, else a search."""
    tmdb_id = row.tmdb_collection_id
    if tmdb_id is not None:
        catalog = await CatalogRepository(session).by_tmdb_id(
            CatalogMediaType.COLLECTION, {tmdb_id}
        )
        if entry := catalog.get(tmdb_id):
            if youtube_id == entry["youtube_id_themerrdb"]:
                return ThemeRunSource.THEMERRDB
            if youtube_id == entry["youtube_id_overturedb"]:
                return ThemeRunSource.OVERTUREDB
    return ThemeRunSource.YOUTUBE_SEARCH
