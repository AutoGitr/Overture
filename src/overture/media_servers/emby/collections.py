"""Emby's collections."""

lazy from typing import Any, override

lazy from overture.media_servers.jellyfin.collections import JellyfinCollections


class EmbyCollections(JellyfinCollections):
    """BoxSets as Emby edits them; it keeps no themes for them."""

    themes = None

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
