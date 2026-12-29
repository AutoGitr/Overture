"""What a media server can do with collections, each capability its own object.

Collections offer ``smart`` only when the server evaluates filters of its own,
and ``themes`` as it keeps them, so code can only ask a server for what it does.
"""

lazy from abc import ABC, abstractmethod
lazy from collections.abc import Mapping, Sequence
lazy from typing import Literal

lazy from overture.domain import ArtType, CollectionOrder, DeliveryChannel, MediaType
lazy from overture.media_servers.adapters import (
    CollectionDetails,
    MemberWrite,
    PlacedCollection,
    ServerCollection,
)


class UploadThemes(ABC):
    """The server stores uploaded collection themes."""

    @abstractmethod
    async def upload(self, server_item_id: str, mp3_bytes: bytes) -> str:
        """Upload an MP3 as the collection's theme; return the theme's ID."""

    @abstractmethod
    async def delete_theme(self, server_item_id: str) -> None:
        """Delete the collection's theme."""


class SmartCollections(ABC):
    """The server's own filters: smart collections, their values, and labels."""

    @abstractmethod
    async def create(
        self, library_id: str, title: str, media_type: MediaType, filter_query: str
    ) -> PlacedCollection:
        """Create a smart collection backed by a server filter query."""

    @abstractmethod
    async def update_filter(
        self,
        server_collection_id: str,
        library_id: str,
        media_type: MediaType,
        filter_query: str,
    ) -> None:
        """Update the server filter query of an existing smart collection."""

    @abstractmethod
    async def filter_of(self, server_collection_id: str) -> str:
        """Return the filter query a smart collection made on the server keeps."""

    @abstractmethod
    async def filter_choices(
        self, library_id: str, media_type: MediaType, field: str
    ) -> list[tuple[str, str]]:
        """List the keys and names a smart filter field accepts in a section."""

    @abstractmethod
    async def item_filter_choices(
        self, server_item_id: str, field: str
    ) -> list[tuple[str, str]]:
        """List the keys and names of the values one item holds in a filter field."""

    @abstractmethod
    async def find_matching(
        self, library_id: str, media_type: MediaType, filter_query: str, size: int
    ) -> tuple[int, list[str]]:
        """How many items a smart filter matches, and the first *size* IDs."""

    @abstractmethod
    async def order_hubs(
        self, library_id: str, server_collection_ids: Sequence[str]
    ) -> None:
        """Order promoted collections' Home rows, first to last."""

    @abstractmethod
    async def sync_labels(
        self,
        library_id: str,
        media_type: MediaType,
        label: str,
        *,
        add: Mapping[str, Sequence[str]],
        remove_ids: list[str],
    ) -> None:
        """Add and remove a managed label on library items."""


class ServerCollections(ABC):
    """The collections one media server keeps."""

    #: How the server keeps a collection's theme: uploaded to it, as the file it
    #: plays from the collection's folder, or not at all.
    themes: UploadThemes | Literal[DeliveryChannel.FILE] | None = None
    #: The server's own filters, when it evaluates any.
    smart: SmartCollections | None = None

    @abstractmethod
    async def list_all(self) -> list[ServerCollection]:
        """Return the server's collections."""

    @abstractmethod
    async def create(
        self, library_id: str, title: str, media_type: MediaType, member_ids: list[str]
    ) -> PlacedCollection:
        """Create a collection holding *member_ids*, or the first of them.

        A server whose request holds only some makes it with those; the
        membership write that follows a creation adds the rest.
        """

    @abstractmethod
    async def find(self, library_id: str, title: str) -> PlacedCollection | None:
        """The server's first collection titled *title* in the library, any case."""

    @abstractmethod
    async def delete(self, server_collection_id: str) -> None:
        """Delete a collection without deleting its media."""

    @abstractmethod
    async def exists(self, server_collection_id: str) -> bool:
        """Whether the server still holds the collection."""

    @abstractmethod
    async def update_details(
        self,
        server_collection_id: str,
        library_id: str,
        details: CollectionDetails,
    ) -> None:
        """Update collection metadata and supported display options."""

    @abstractmethod
    async def member_ids(self, server_collection_id: str) -> list[str]:
        """Read current membership before applying append thresholds."""

    @abstractmethod
    async def set_members(
        self,
        server_collection_id: str,
        server_item_ids: list[str],
        *,
        order: CollectionOrder,
        append: bool = False,
    ) -> MemberWrite:
        """Apply a membership diff, then the supported member order."""

    @abstractmethod
    async def upload_art(
        self,
        server_collection_id: str,
        art_type: ArtType,
        image_bytes: bytes,
        mime_type: str,
    ) -> None:
        """Upload already validated artwork bytes."""
