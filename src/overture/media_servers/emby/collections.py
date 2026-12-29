"""Emby's collections."""

lazy import asyncio
lazy from typing import Any, override

lazy from overture.domain import CollectionOrder, MediaType
lazy from overture.media_servers.adapters import MemberWrite, PlacedCollection
lazy from overture.media_servers.jellyfin.collections import JellyfinCollections

#: How long a BoxSet's Etag holds still once Emby is done with it. A refresh
#: took up to 0.2 seconds for 200 members.
_SETTLE_SECONDS = 0.5
_SETTLE_ROUNDS = 20


class EmbyCollections(JellyfinCollections):
    """BoxSets as Emby edits them; it keeps no themes for them."""

    themes = None

    @override
    async def create(
        self, library_id: str, title: str, media_type: MediaType, member_ids: list[str]
    ) -> PlacedCollection:
        placed = await super().create(library_id, title, media_type, member_ids)
        await self._refreshed(placed.id)
        return placed

    @override
    async def set_members(
        self,
        server_collection_id: str,
        server_item_ids: list[str],
        *,
        order: CollectionOrder,
        append: bool = False,
    ) -> MemberWrite:
        write = await super().set_members(
            server_collection_id, server_item_ids, order=order, append=append
        )
        if write.added or write.removed:
            await self._refreshed(server_collection_id)
        return write

    async def _refreshed(self, collection_id: str) -> None:
        """Wait until Emby has stopped saving the BoxSet.

        Making a BoxSet and changing its members each start a refresh, which
        ends by saving the title, sort title and summary it began with over any
        written meanwhile. Emby does not say when it ends, but a save changes
        the Etag. Texts a slower refresh still undoes are written by the next
        sync.
        """
        held: str | None = None
        for _ in range(_SETTLE_ROUNDS):
            boxset = await self._api.find(collection_id)
            etag = boxset.get("Etag") if boxset else None
            if etag == held:
                return
            held = etag
            await asyncio.sleep(_SETTLE_SECONDS)

    @staticmethod
    @override
    def _set_sort_title(details: dict[str, Any], sort_title: str) -> None:
        """Set or, when empty, release the sort title in an item update.

        Emby derives the sort name from the title on every refresh unless
        ``SortName`` is a locked field, as its own editor locks it.
        """
        held: list[str] = details.get("LockedFields") or []
        locked = [field for field in held if field != "SortName"]
        details["ForcedSortName"] = sort_title or None
        details["SortName"] = sort_title or None
        details["LockedFields"] = [*locked, "SortName"] if sort_title else locked

    @override
    async def _editor_item(self, item_id: str) -> object:
        return await self._api.get(
            f"/Users/{await self._api.administrator()}/Items/{item_id}"
        )

    @override
    async def _member_reader(self) -> dict[str, str]:
        """Emby lists a BoxSet's items to an API key."""
        return {}
