"""The connection to a Jellyfin server, whose MediaBrowser API Emby shares."""

lazy from collections.abc import AsyncIterator
lazy from typing import ClassVar, override
lazy from urllib.parse import urlencode

lazy import httpx2

lazy from overture.domain import ArtType
lazy from overture.integrations.http import create_client
lazy from overture.media_servers.connection import MediaServerConnection
lazy from overture.media_servers.errors import MediaServerError
lazy from overture.media_servers.wire import (
    MEDIA_BROWSER_ITEMS,
    MediaBrowserItem,
    media_browser_page,
    media_browser_server_id,
    media_browser_users,
)

#: The MediaBrowser image type that holds each art type.
IMAGE_TYPES = frozendict(
    {
        ArtType.POSTER: "Primary",
        ArtType.SEASON_POSTER: "Primary",
        ArtType.BACKGROUND: "Backdrop",
    }
)


def provider_ids(item: MediaBrowserItem) -> dict[str, str]:
    """Return an item's external IDs, keyed by lowercase provider name."""
    return {
        key.lower(): str(value)
        for key, value in (item.get("ProviderIds") or {}).items()
    }


class JellyfinConnection(MediaServerConnection):
    """Requests to the Jellyfin API."""

    _PAGE_PARAMETERS: ClassVar[tuple[str, str]] = ("startIndex", "limit")
    _ROWS_KEY: ClassVar[str] = "Items"
    _page = staticmethod(media_browser_page)
    # Each page re-runs the whole query: 16,571 episodes took 14 s in pages of
    # 100 and 0.6 s unpaged, while parsing costs about 4 KB per row. 5000 rows
    # stay near unpaged speed with a bounded page.
    _PAGE_SIZE: ClassVar[int] = 5000
    #: Item fields a library listing asks for. People is resolved per credit on
    #: the server, so listings carry only the title's Etag (its DateLastSaved)
    #: and the credits are fetched when it changes.
    ITEM_FIELDS: ClassVar[str] = (
        "Genres,ProviderIds,Path,Studios,DateCreated,DateLastMediaAdded,"
        "Tags,ProductionLocations,Width,SortName,MediaSources,Etag"
    )

    @property
    def web_base_url(self) -> str:
        """The server's address, as its web interface is reached."""
        return self.server.url.rstrip("/")

    @property
    def api_base_url(self) -> str:
        """The address the API is reached at."""
        return self.web_base_url

    @property
    @override
    def auth_headers(self) -> dict[str, str]:
        token = self.server.api_key.get_secret_value()
        return {"Authorization": f'MediaBrowser Token="{token}"'}

    @staticmethod
    def query_params(**params: str) -> dict[str, str]:
        """Spell query parameters the way this server expects them."""
        return params

    def api_url(self, path: str, **params: str) -> str:
        """Return the API URL of *path* with *params* as its query."""
        url = f"{self.api_base_url}/{path.lstrip('/')}"
        return f"{url}?{urlencode(self.query_params(**params))}" if params else url

    @override
    async def _create_client(self) -> httpx2.AsyncClient:
        return create_client(
            base_url=self.api_base_url,
            transport=self._transport,
            verify=self.server.verify_tls_for(),
            headers={**self.auth_headers, "Accept": "application/json"},
        )

    @override
    async def identify(self) -> str:
        return media_browser_server_id(await self.get("/System/Info"))

    async def items(
        self, path: str = "/Items", **params: str
    ) -> list[MediaBrowserItem]:
        """Return every page of a listing."""
        return await self.pages(
            path, MEDIA_BROWSER_ITEMS, identity="Id", params=self.query_params(**params)
        )

    def snapshot(self, **params: str) -> AsyncIterator[list[MediaBrowserItem]]:
        """Yield the pages of a listing the sync takes for complete."""
        return self.page_batches(
            "/Items",
            MEDIA_BROWSER_ITEMS,
            identity="Id",
            params=self.query_params(**params),
            snapshot=True,
        )

    async def find(self, item_id: str) -> MediaBrowserItem | None:
        """Return the item with the fields a listing reads, or ``None``.

        Asked as a query by ID: Jellyfin 12 refuses ``/Items/{id}`` without a
        user, which an API key has none of.
        """
        rows = await self.items(ids=item_id, fields=self.ITEM_FIELDS)
        if not rows:
            return None
        if len(rows) != 1 or rows[0]["Id"] != item_id:
            raise MediaServerError(f"{self.server.title} did not return item {item_id}")
        return rows[0]

    async def item(self, item_id: str) -> MediaBrowserItem:
        """Return the item with the fields a listing reads.

        Raises:
            MediaServerError: The server holds no such item.
        """
        if (item := await self.find(item_id)) is None:
            raise MediaServerError(f"{self.server.title} did not return item {item_id}")
        return item

    def image_url(self, item: MediaBrowserItem, art_type: ArtType) -> str | None:
        """Return the image an item shows, by the tag that changes with it."""
        tag = (
            next(iter(item.get("BackdropImageTags") or []), None)
            if art_type is ArtType.BACKGROUND
            else (item.get("ImageTags") or {}).get("Primary")
        )
        path = f"/Items/{item['Id']}/Images/{IMAGE_TYPES[art_type]}"
        return self.api_url(path, tag=tag) if tag else None

    async def administrator(self) -> str:
        """The ID of a user who sees every library, fetched once."""

        async def fetch() -> str:
            admin = next(
                (
                    user
                    for user in media_browser_users(await self.get("/Users"))
                    if (user.get("Policy") or {}).get("IsAdministrator")
                ),
                None,
            )
            if admin is None:
                raise MediaServerError(
                    f"{self.server.title} has no administrator to list "
                    "collection members as"
                )
            return str(admin["Id"])

        return await self.cache.get_or_compute(("administrator",), fetch)

    async def delete_item(self, item_id: str) -> None:
        """Delete the item from the server."""
        await self.request("DELETE", f"/Items/{item_id}")
