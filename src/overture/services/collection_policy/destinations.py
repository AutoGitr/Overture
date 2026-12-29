"""Where each of a collection's assets has to be: one rule for every writer."""

lazy from overture.db.ledger import Destination, place
lazy from overture.db.models.media_collection import MediaCollection
lazy from overture.domain import ITEM_ASSETS, DeliveryChannel, ServerAsset
lazy from overture.media_servers.collections import (
    UploadThemes,
)
lazy from overture.media_servers.registry import ProviderRegistry


def collection_destinations(
    row: MediaCollection, kind: ServerAsset, provider_registry: ProviderRegistry
) -> list[Destination]:
    """Return the server copies a collection's *kind* is delivered to.

    Art is uploaded to every copy. A theme is uploaded to each Plex copy, and
    written once per Jellyfin server to the folder its copies share; a server
    that keeps no collection themes, or has no folder set for them, takes
    none. A copy on a server no longer configured is not delivered to.
    """
    destinations: list[Destination] = []
    seen_folders: set[int] = set()
    for copy in row.placed:
        if (provider := provider_registry.find(copy.server_id)) is None:
            continue
        place = (copy.server_id, copy.server_item_id)
        themes = provider.collections.themes
        if kind is not ServerAsset.THEME or isinstance(themes, UploadThemes):
            destinations.append(Destination(*place, channel=DeliveryChannel.UPLOAD))
        elif (
            themes is DeliveryChannel.FILE
            and provider.server.collections_path is not None
            and copy.server_id not in seen_folders
        ):
            seen_folders.add(copy.server_id)
            destinations.append(Destination(*place, channel=DeliveryChannel.FILE))
    return destinations


def place_collection(row: MediaCollection, provider_registry: ProviderRegistry) -> None:
    """Make the collection's server copies the places each of its assets has to be."""
    for kind in ITEM_ASSETS:
        place(row, kind, collection_destinations(row, kind, provider_registry))
