"""Emby adapter built on the MediaBrowser behaviour it shares with Jellyfin."""

lazy from typing import ClassVar, override

lazy from overture.domain import ServerType
lazy from overture.media_servers.adapters import ServerWebLinks
lazy from overture.media_servers.emby.collections import EmbyCollections
lazy from overture.media_servers.emby.connection import EmbyConnection
lazy from overture.media_servers.jellyfin.collections import JellyfinCollections
lazy from overture.media_servers.jellyfin.connection import JellyfinConnection
lazy from overture.media_servers.jellyfin.provider import JellyfinProvider
lazy from overture.media_servers.wire import MEDIA_BROWSER_SECTIONS, MediaBrowserSection


class EmbyProvider(JellyfinProvider):
    """Adapt Emby responses to the shared media-server contract."""

    server_type: ClassVar[ServerType] = ServerType.EMBY
    _CONNECTION: ClassVar[type[JellyfinConnection]] = EmbyConnection
    _COLLECTIONS: ClassVar[type[JellyfinCollections]] = EmbyCollections
    _UNGROUPED: ClassVar[dict[str, str]] = {"groupItemsIntoCollections": "false"}
    _THEME_FIELDS: ClassVar[dict[str, str]] = {"fields": "Path"}

    @override
    async def _library_rows(self) -> list[MediaBrowserSection]:
        return await self.api.pages(
            "/Library/VirtualFolders/Query", MEDIA_BROWSER_SECTIONS, identity="ItemId"
        )

    @override
    async def web_links(self) -> ServerWebLinks:
        """Return Emby web links, which name the server as well as the item."""
        server_id = await self.api.cache.get_or_compute(
            ("server_id",), self.api.identify
        )
        link = (
            f"{self.api.web_base_url}/web/index.html#!/item?id={{id}}"
            f"&serverId={server_id}"
        )
        return ServerWebLinks(item=link, collection=link)
