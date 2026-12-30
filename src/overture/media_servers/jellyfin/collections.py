"""Jellyfin's and Emby's collections, their BoxSets."""

lazy import base64
lazy from itertools import batched
lazy from typing import Any, override

lazy from overture.domain import ArtType, CollectionOrder, DeliveryChannel, MediaType
lazy from overture.media_servers.adapters import (
    CollectionDetails,
    MemberChange,
    MemberWrite,
    PlacedCollection,
    ServerCollection,
)
lazy from overture.media_servers.collections import ServerCollections
lazy from overture.media_servers.errors import MediaServerError
lazy from overture.media_servers.jellyfin.connection import (
    IMAGE_TYPES,
    JellyfinConnection,
    provider_ids,
)
lazy from overture.media_servers.wire import (
    MediaBrowserItem,
    media_browser_server_id,
    wire_object,
)
lazy from overture.utils.time import parse_utc_datetime

#: Ids per collection creation or membership write, which carries them in the
#: query string. A 32-character ID spells 35 with its encoded comma, so 200 fit
#: the 8 KiB request line Kestrel accepts by default; more fail with 414.
MEMBER_BATCH = 200

#: How often a membership change is written before what the server holds stands.
_WRITE_ROUNDS = 3


class JellyfinCollections(ServerCollections):
    """BoxSets, which the server keeps outside its libraries.

    Jellyfin plays a BoxSet's theme from the file in its folder.
    """

    themes = DeliveryChannel.FILE

    def __init__(self, api: JellyfinConnection) -> None:
        self._api = api

    async def _boxsets(self) -> list[MediaBrowserItem]:
        """Return every BoxSet with its folder and provider IDs."""
        return await self._api.items(
            includeItemTypes="BoxSet",
            recursive="true",
            fields="Genres,ProviderIds,Path,DateCreated,Overview",
            enableImages="true",
            enableImageTypes="Primary,Backdrop",
            imageTypeLimit="1",
            enableUserData="false",
        )

    @override
    async def list_all(self) -> list[ServerCollection]:
        """Return every BoxSet with its members."""
        return [
            await self._server_collection(boxset) for boxset in await self._boxsets()
        ]

    async def _server_collection(self, boxset: MediaBrowserItem) -> ServerCollection:
        tmdb_id = provider_ids(boxset).get("tmdb", "")
        return ServerCollection(
            id=boxset["Id"],
            title=boxset.get("Name") or "",
            member_ids=tuple(await self.member_ids(boxset["Id"])),
            summary=boxset.get("Overview") or None,
            thumb_url=self._api.image_url(boxset, ArtType.POSTER),
            art_url=self._api.image_url(boxset, ArtType.BACKGROUND),
            tmdb_id=int(tmdb_id) if tmdb_id.isdecimal() else None,
            path=boxset.get("Path"),
            added_at=parse_utc_datetime(boxset.get("DateCreated")),
        )

    @override
    async def find(self, library_id: str, title: str) -> PlacedCollection | None:
        """BoxSets are outside the libraries, so any of the title is the one."""
        wanted = title.casefold()
        for boxset in await self._boxsets():
            if (boxset.get("Name") or "").casefold() == wanted:
                return PlacedCollection(boxset["Id"], boxset.get("Path"))
        return None

    @override
    async def create(
        self, library_id: str, title: str, media_type: MediaType, member_ids: list[str]
    ) -> PlacedCollection:
        """Create a locked BoxSet holding the first batch of *member_ids*.

        It is one request, so the server makes the BoxSet or not; the members
        past the batch the request line holds are for the membership write
        that follows. Emby refuses a BoxSet made without items, so
        *member_ids* are never empty. The BoxSet is locked from birth: the
        server refreshes a new one at once, and an unlocked one takes the name,
        overview and art of the TMDB collection its name matches best, so
        "Foreign" would become "The Foreign Exchange Student Collection".
        Locking it as it is made locks no member.
        """
        response = await self._api.request(
            "POST",
            "/Collections",
            params=self._api.query_params(
                name=title, ids=",".join(member_ids[:MEMBER_BATCH]), isLocked="true"
            ),
        )
        boxset_id = media_browser_server_id(self._api.read(response))
        return PlacedCollection(
            boxset_id, (await self._api.item(boxset_id)).get("Path")
        )

    @override
    async def delete(self, server_collection_id: str) -> None:
        await self._api.delete_item(server_collection_id)

    @override
    async def exists(self, server_collection_id: str) -> bool:
        return await self._api.find(server_collection_id) is not None

    @override
    async def member_ids(self, server_collection_id: str) -> list[str]:
        members = await self._api.items(
            parentId=server_collection_id,
            **await self._member_reader(),
            enableImages="false",
            enableUserData="false",
        )
        return [member["Id"] for member in members]

    async def _member_reader(self) -> dict[str, str]:
        """Who a BoxSet's items are listed to.

        Jellyfin 12 lists them only to a user, and an API key has none, so they
        are asked for as an administrator, who sees every library.
        """
        return {"userId": await self._api.administrator()}

    @override
    async def set_members(
        self,
        server_collection_id: str,
        server_item_ids: list[str],
        *,
        order: CollectionOrder,
        append: bool = False,
    ) -> MemberWrite:
        """Apply only additions and removals to a BoxSet, until it holds them.

        A library scan or a refresh saves the whole BoxSet as it was when the
        server read it, which undoes a change made meanwhile. The members are
        read back, and what was undone is written again. A few rounds are
        enough, and end for a member the server never lists.
        """
        change = remaining = MemberChange.between(
            await self.member_ids(server_collection_id), server_item_ids, append=append
        )
        for _ in range(_WRITE_ROUNDS):
            if not remaining.additions and not remaining.removals:
                break
            await self._change_members(
                "POST", server_collection_id, remaining.additions
            )
            await self._change_members(
                "DELETE", server_collection_id, remaining.removals
            )
            remaining = MemberChange.between(
                await self.member_ids(server_collection_id),
                server_item_ids,
                append=append,
            )
        return change.write

    async def _change_members(
        self, method: str, collection_id: str, member_ids: list[str]
    ) -> None:
        """Add (``POST``) or remove (``DELETE``) BoxSet members in batches.

        Each batch is retried like a read, as a member already added or
        removed is left as it is.
        """
        for batch in batched(member_ids, MEMBER_BATCH, strict=False):
            await self._api.request(
                method,
                f"/Collections/{collection_id}/Items",
                params=self._api.query_params(ids=",".join(batch)),
                idempotent=True,
            )

    @override
    async def update_details(
        self,
        server_collection_id: str,
        library_id: str,
        details: CollectionDetails,
    ) -> None:
        """Send the details a BoxSet keeps, in the complete DTO the server requires.

        A BoxSet keeps no mode, visibility or filtering. The fields Overture
        writes are locked, so a metadata refresh never takes the name or
        overview of the TMDB collection the title resembles. Only fields are
        locked: changing the item's own lock locks or unlocks every item the
        BoxSet holds as well. An empty summary is handed back to the server,
        unlocked.
        """
        item = await self._editable(server_collection_id)
        held: list[str] = item.get("LockedFields") or []
        item.update(
            Name=details.title,
            Overview=details.summary,
            DisplayOrder="PremiereDate"
            if details.order is CollectionOrder.RELEASE_ASC
            else "SortName",
            LockedFields=[
                *(field for field in held if field not in {"Name", "Overview"}),
                "Name",
                *(["Overview"] if details.summary else []),
            ],
        )
        self._set_sort_title(item, details.sort_title)
        # The whole item is sent, so sending it again changes nothing more.
        await self._api.request(
            "POST", f"/Items/{server_collection_id}", json=item, idempotent=True
        )

    @staticmethod
    def _set_sort_title(details: dict[str, Any], sort_title: str) -> None:
        """Set or, when empty, release the sort title in an item update.

        Jellyfin keeps a forced sort name through refreshes and refuses
        ``SortName`` as a locked field.
        """
        details["ForcedSortName"] = sort_title or None

    @override
    async def upload_art(
        self,
        server_collection_id: str,
        art_type: ArtType,
        image_bytes: bytes,
        mime_type: str,
    ) -> None:
        """MediaBrowser accepts base64 image data with the original image type.

        Backdrops are indexed, so index 0 replaces the backdrop the BoxSet
        shows instead of appending behind one it already holds.
        """
        image_type = IMAGE_TYPES[art_type]
        slot = f"{image_type}/0" if art_type is ArtType.BACKGROUND else image_type
        await self._api.request(
            "POST",
            f"/Items/{server_collection_id}/Images/{slot}",
            content=base64.b64encode(image_bytes),
            headers={"Content-Type": mime_type},
        )

    async def _editable(self, collection_id: str) -> dict[str, Any]:
        """Read the collection as the server's metadata editor does, every field kept.

        An update replaces the item with what it sends, so it starts from this:
        its locks among it. An update without ``LockData`` would unlock the
        collection and, with it, every item it holds.
        """
        item = wire_object(await self._editor_item(collection_id))
        if item.get("Id") != collection_id or "LockData" not in item:
            raise MediaServerError(
                f"{self._api.server.title} did not return collection {collection_id} "
                "whole, so it is left as it is"
            )
        return item

    async def _editor_item(self, item_id: str) -> object:
        """One item with every field, as a user who sees every library reads it."""
        return await self._api.get(
            f"/Items/{item_id}", params={"userId": await self._api.administrator()}
        )
