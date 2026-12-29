"""Shared media-server provider base implementation."""

lazy from abc import ABC, abstractmethod
lazy from collections.abc import AsyncIterator, Collection
lazy from dataclasses import replace
lazy from datetime import datetime
lazy from typing import ClassVar

lazy from overture.config import MediaServerConfig
lazy from overture.domain import (
    ArtType,
    ImageSize,
    ServerAsset,
    ServerType,
    TermKind,
    library_id,
    library_parts,
    media_sort_key,
)
lazy from overture.media_servers.adapters import (
    ServerItem,
    ServerSection,
    ServerTheme,
    ServerWebLinks,
)
lazy from overture.media_servers.collections import ServerCollections
lazy from overture.media_servers.connection import MediaServerConnection
lazy from overture.media_servers.errors import MediaServerError
lazy from overture.media_servers.health import MediaServerHealthTracker
lazy from overture.schemas.art import ArtCandidate


class BaseMediaServerProvider[C: MediaServerConnection](ABC):
    """Adapt one media server's API to the operations Overture relies on.

    The provider owns the connection to its server. It is the boundary between
    the server's terms and Overture's: libraries leave it with IDs that name the
    server (:func:`~overture.domain.library_id`), and folders with the paths
    Overture sees them at (the server's ``PATH_MAP``).
    """

    server_type: ClassVar[ServerType]
    #: The server keeps collections outside its libraries, so one can hold
    #: movies and shows from several; otherwise a library holds its own.
    collections_span_libraries: ClassVar[bool] = False
    #: The server's collections, which each kind of server sets.
    collections: ServerCollections

    def __init__(self, api: C, *, server_id: int) -> None:
        self.api = api
        #: The database's ID of the server, which its library IDs carry.
        self.server_id = server_id

    @property
    def server(self) -> MediaServerConfig:
        """The configuration of the server this provider talks to."""
        return self.api.server

    @property
    def health(self) -> MediaServerHealthTracker:
        """Whether this server answered its last request."""
        return self.api.health

    def library_id(self, key: str) -> str:
        """Return Overture's ID of the server's library *key*."""
        return library_id(self.server_id, key)

    def section_key(self, library: str) -> str:
        """Return the server's own key of one of its libraries.

        Raises:
            MediaServerError: When *library* is not one of this server's.
        """
        parts = library_parts(library)
        if parts is None or parts.server_id != self.server_id:
            raise MediaServerError(
                f"Library {library} is not one of {self.server.title}'s"
            )
        return parts.key

    async def get_sections(self) -> list[ServerSection]:
        """Return the movie and show libraries, movies first, then by title."""
        return sorted(
            (
                replace(section, library_id=self.library_id(section.key))
                for section in await self._list_sections()
            ),
            key=lambda section: media_sort_key(
                section.media_type, section.title, section.key
            ),
        )

    async def select_sections(
        self, library_ids: Collection[str] | None
    ) -> list[ServerSection]:
        """Return the libraries *library_ids* names, or every one without a filter."""
        sections = await self.get_sections()
        if not library_ids:
            return sections
        wanted = set(library_ids)
        return [section for section in sections if section.library_id in wanted]

    @abstractmethod
    async def _list_sections(self) -> list[ServerSection]:
        """Return the server's movie and show libraries."""

    def iter_items(
        self, library_ids: list[str] | None = None
    ) -> AsyncIterator[list[ServerItem]]:
        """Yield bounded provider pages for a complete listing."""
        return self._local_pages(self._iter_items(library_ids, None))

    def iter_items_since(
        self, since: datetime, library_ids: list[str] | None = None
    ) -> AsyncIterator[list[ServerItem]]:
        """Yield bounded pages of the items added or updated after *since*."""
        return self._local_pages(self._iter_items(library_ids, since))

    async def _local_pages(
        self, pages: AsyncIterator[list[ServerItem]]
    ) -> AsyncIterator[list[ServerItem]]:
        """Give listed items the folders Overture sees them at."""
        async for page in pages:
            for item in page:
                if item.folder_path:
                    item.folder_path = self.server.local_path(item.folder_path)
            yield page

    @abstractmethod
    def _iter_items(
        self, library_ids: list[str] | None, since: datetime | None
    ) -> AsyncIterator[list[ServerItem]]:
        """Yield listing pages, keeping only items changed after *since*.

        Implementations filter before reading a show's seasons, so a poll
        asks the server for details of the shows it reports and no others.
        """

    @staticmethod
    def changed_since(item: ServerItem, since: datetime | None) -> bool:
        """Return whether *item* was added or updated after *since*."""
        if since is None:
            return True
        times = [t for t in (item.server_updated_at, item.server_added_at) if t]
        return bool(times) and max(times) > since

    @abstractmethod
    async def get_credits(
        self, server_item_ids: list[str]
    ) -> dict[str, dict[TermKind, tuple[str, ...]]]:
        """Return the credits of titles listed with a ``credits_etag``."""

    @abstractmethod
    async def find_season_id(self, server_item_id: str, season_num: int) -> str | None:
        """Find the server's ID of one season of a show."""

    async def test_connection(self) -> bool:
        """Return whether the media server answers with its identity."""
        try:
            await self.api.identify()
        except MediaServerError:
            return False
        return True

    async def require_reachable(self) -> None:
        """Probe a server last seen down, so a run fails once instead of per item.

        Raises:
            MediaServerError: When the server still does not answer.
        """
        if self.health.current.down and not await self.test_connection():
            raise MediaServerError(
                self.health.current.message or f"{self.server.title} is unreachable"
            )

    @abstractmethod
    async def refresh_item(
        self, item_id: str, *, unlock: Collection[ServerAsset]
    ) -> None:
        """Ask the media server to reload an item, unlocking *unlock* first.

        Only servers that lock edited fields (Plex) act on *unlock*; a locked
        field keeps its current value through a refresh.
        """

    @abstractmethod
    async def web_links(self) -> ServerWebLinks:
        """Return where the server's web app opens items and collections."""

    @abstractmethod
    async def item_image_url(
        self, server_item_id: str, art_type: ArtType, size: ImageSize | None
    ) -> str:
        """Return where the server serves an item's art, scaled to *size*."""

    @abstractmethod
    async def collection_image_url(
        self,
        server_item_id: str,
        art_type: ArtType,
        size: ImageSize | None,
        *,
        current_url: str,
    ) -> str:
        """Return where the server serves a collection's image, scaled to *size*.

        *current_url* is the image sync saw, for servers that address a
        collection's images by path rather than by item.
        """

    def get_download_headers(self, url: str) -> dict[str, str]:
        """Return the server's credentials, for its own trusted URLs only."""
        if self.server.is_trusted_url(url):
            return self.api.auth_headers
        return {}

    @abstractmethod
    async def current_image_url(
        self, server_item_id: str, art_type: ArtType
    ) -> str | None:
        """Return the image an item, season or collection shows, ``None`` without one.

        The link changes with the image. A collection's is the one
        ``collections.list_all`` reports.
        """

    async def get_art_candidates(
        self, server_item_id: str, art_type: ArtType
    ) -> list[ArtCandidate]:
        """Return the artwork the server offers for one slot."""
        return await self.api.cache.get_or_compute(
            ("art", server_item_id, art_type),
            self._list_art,
            server_item_id,
            art_type,
        )

    @abstractmethod
    async def _list_art(
        self, server_item_id: str, art_type: ArtType
    ) -> list[ArtCandidate]:
        """Ask the server for the artwork it offers for one slot."""

    async def get_theme_songs(self, server_item_id: str) -> list[ServerTheme]:
        """Return the item's theme songs, with the paths Overture sees them at."""
        return [
            replace(theme, path=self.server.local_path(theme.path))
            if theme.path
            else theme
            for theme in await self._list_themes(server_item_id)
        ]

    @abstractmethod
    async def _list_themes(self, server_item_id: str) -> list[ServerTheme]:
        """Return the item's theme songs with the file each one plays."""

    @abstractmethod
    async def delete_art(self, server_id: str, art_type: ArtType) -> None:
        """Delete the server's image of an item, season or collection."""

    @abstractmethod
    async def delete_theme(self, server_item_id: str, theme_id: str | None) -> None:
        """Delete an item's theme song."""

    async def close(self) -> None:
        """Close the connection."""
        await self.api.close()
