"""Removing assets of titles and collections, each committed on its own."""

lazy from overture.domain import ArtType
lazy from overture.schemas.removal import (
    AssetRemoval,
    AssetRemovalRequest,
    AssetRemovalResult,
    RemovalTarget,
)
lazy from overture.services.art.collection_art import CollectionArtService
lazy from overture.services.art.service import ArtService
lazy from overture.services.collections.themes import CollectionThemes
lazy from overture.services.themes import ThemesService
lazy from overture.utils.failures import Failure, attempt


class AssetRemovals:
    """Hand each removal to the service that owns the asset's selection."""

    def __init__(
        self,
        *,
        art: ArtService,
        themes: ThemesService,
        collection_art: CollectionArtService,
        collection_themes: CollectionThemes,
    ) -> None:
        self._art = art
        self._themes = themes
        self._collection_art = collection_art
        self._collection_themes = collection_themes

    async def run(self, request: AssetRemovalRequest) -> AssetRemovalResult:
        """Remove the asset of every record named, whatever fails for another."""
        target = request.target
        remove = self._from_item if target.item_ids else self._from_collection
        noun = "item" if target.item_ids else "collection"
        result = AssetRemovalResult()
        for record_id in target.item_ids or target.collection_ids:
            removed = await attempt(
                f"Removing the {target.asset} of {noun} {record_id}",
                remove(record_id, target, request.removal),
            )
            if isinstance(removed, Failure):
                result.errors[record_id] = removed.reason
            else:
                result.ids.append(record_id)
        return result

    async def _from_item(
        self, item_id: int, target: RemovalTarget, removal: AssetRemoval
    ) -> None:
        if target.asset == "theme":
            await self._themes.remove(item_id, removal)
        else:
            await self._art.remove(item_id, target.asset, removal, target.season_id)

    async def _from_collection(
        self, collection_id: int, target: RemovalTarget, removal: AssetRemoval
    ) -> None:
        if target.asset == "theme":
            await self._collection_themes.remove(collection_id, removal)
        else:
            art_type = target.asset if isinstance(target.asset, ArtType) else None
            await self._collection_art.remove(collection_id, art_type, removal)
