"""Plex's collections, in its movie and show libraries."""

lazy import asyncio
lazy import bisect
lazy import urllib.parse
lazy from collections.abc import Mapping, Sequence
lazy from http import HTTPStatus
lazy from itertools import batched
lazy from typing import Any, override

lazy import httpx2

lazy from overture.domain import (
    ArtType,
    CollectionFiltering,
    CollectionMode,
    CollectionOrder,
    MediaType,
)
lazy from overture.media_servers.adapters import (
    CollectionDetails,
    MemberChange,
    MemberWrite,
    PlacedCollection,
    ServerCollection,
    ServerSection,
)
lazy from overture.media_servers.base import BaseMediaServerProvider
lazy from overture.media_servers.collections import (
    ServerCollections,
    SmartCollections,
    UploadThemes,
)
lazy from overture.media_servers.errors import MediaServerError
lazy from overture.media_servers.plex.connection import ARTWORK_LISTING, PlexConnection
lazy from overture.media_servers.plex.filters import (
    KEYS_ONLY,
    PLEX_TYPES,
    collections_of,
    filter_choices,
    is_smart,
    item_filter_choices,
)
lazy from overture.media_servers.wire import (
    PLEX_ITEMS,
    PlexMetadata,
    plex_items,
    plex_page,
)
lazy from overture.utils.time import parse_utc_datetime

#: Plex's metadata type number for collections.
_COLLECTION_TYPE = 18
#: Seconds to wait for Plex to optimize its database, which rewrites all of it.
_OPTIMIZE_TIMEOUT = 600
#: The member orders Plex keeps itself; others are stored as a custom order.
_SORTS: frozendict[CollectionOrder, int] = frozendict(
    {
        CollectionOrder.RELEASE_ASC: 0,
        CollectionOrder.TITLE_ASC: 1,
    }
)
PLEX_CUSTOM_SORT = 2
#: The collection preferences Plex stores as numbers, as plexapi names them.
_MODES: frozendict[CollectionMode, int] = frozendict(
    {
        CollectionMode.DEFAULT: -1,
        CollectionMode.HIDE: 0,
        CollectionMode.HIDE_ITEMS: 1,
        CollectionMode.SHOW_ITEMS: 2,
    }
)
_FILTERING: frozendict[CollectionFiltering, int] = frozendict(
    {
        CollectionFiltering.ADMIN: 0,
        CollectionFiltering.USER: 1,
    }
)

#: Collections whose members are read at once: 20 took Plex 1.0 s four at a time,
#: and 3.5 s one by one.
_COLLECTION_READS = 4
#: Plex lists a collection's preferences as the numbers it stores.
_COLLECTION_MODES = frozendict({str(n): mode for mode, n in _MODES.items()})
_COLLECTION_ORDERS = frozendict(
    {
        **{str(n): order for order, n in _SORTS.items()},
        str(PLEX_CUSTOM_SORT): CollectionOrder.CUSTOM,
    }
)
_COLLECTION_FILTERING = frozendict({str(n): mode for mode, n in _FILTERING.items()})


def _collection_hub(section_key: str, collection_id: str) -> str:
    """The name Plex gives a promoted collection's row."""
    return f"custom.collection.{section_key}.{collection_id}"


def longest_ordered_run(current: list[str], wanted: list[str]) -> set[str]:
    """The most items *current* already holds in *wanted*'s order.

    They stay put, so only the others need a move; a longest increasing
    subsequence of their wanted positions, found in O(n log n).
    """
    position = {item: index for index, item in enumerate(wanted)}
    ranks = [position[item] for item in current if item in position]
    tails: list[int] = []
    tail_at: list[int] = []
    previous = [-1] * len(ranks)
    for index, rank in enumerate(ranks):
        at = bisect.bisect_left(tails, rank)
        if at == len(tails):
            tails.append(rank)
            tail_at.append(index)
        else:
            tails[at] = rank
            tail_at[at] = index
        previous[index] = tail_at[at - 1] if at else -1
    settled: set[str] = set()
    index = tail_at[-1] if tail_at else -1
    while index >= 0:
        settled.add(wanted[ranks[index]])
        index = previous[index]
    return settled


async def _library_uri(api: PlexConnection, path: str) -> str:
    """Return the URI naming *path* in this server's library."""
    machine_id = await api.machine_id()
    return f"server://{machine_id}/com.plexapp.plugins.library/library/{path}"


async def _members_uri(api: PlexConnection, member_ids: list[str]) -> str:
    # Without items Plex makes an empty collection, as a separator is.
    items = f"/{','.join(member_ids)}" if member_ids else ""
    return await _library_uri(api, f"metadata{items}")


async def _create(
    provider: BaseMediaServerProvider[PlexConnection],
    library_id: str,
    title: str,
    media_type: MediaType,
    *,
    uri: str,
    smart: bool,
) -> PlacedCollection:
    """Create a collection of what *uri* names: members, or a filter's listing."""
    response = await provider.api.request(
        "POST",
        "/library/collections",
        params={
            "sectionId": provider.section_key(library_id),
            "title": title,
            "smart": int(smart),
            "type": PLEX_TYPES[media_type],
            "uri": uri,
        },
    )
    rows = plex_items(provider.api.container(response))
    if len(rows) != 1:
        raise MediaServerError("Plex did not return the new collection")
    return PlacedCollection(str(rows[0]["ratingKey"]), smart=smart)


class PlexCollections(ServerCollections, UploadThemes):
    """Plex's collections, which keep the themes uploaded to them."""

    def __init__(self, provider: BaseMediaServerProvider[PlexConnection]) -> None:
        self.themes = self
        self.smart = PlexSmartCollections(provider)
        self._provider = provider
        self._api = provider.api

    @override
    async def list_all(self) -> list[ServerCollection]:
        """Return the collections of every movie and show library."""
        listed = [
            (item, section)
            for section in await self._provider.get_sections()
            for item in await collections_of(self._api, section.key)
        ]
        return [
            collection
            for batch in batched(listed, _COLLECTION_READS, strict=False)
            for collection in await asyncio.gather(
                *(self._listed(item, section) for item, section in batch)
            )
        ]

    async def _listed(
        self, item: PlexMetadata, section: ServerSection
    ) -> ServerCollection:
        """Normalize one collection's row, reading its members."""
        rating_key = str(item["ratingKey"])
        thumb, art, theme = item.get("thumb"), item.get("art"), item.get("theme")
        return ServerCollection(
            id=rating_key,
            title=item.get("title") or "",
            member_ids=tuple(await self.member_ids(rating_key)),
            media_type=section.media_type,
            library_id=section.library_id,
            summary=item.get("summary") or None,
            sort_title=item.get("titleSort") or None,
            smart=is_smart(item),
            collection_mode=_COLLECTION_MODES.get(
                str(item.get("collectionMode", "-1"))
            ),
            order_type=_COLLECTION_ORDERS.get(str(item.get("collectionSort", "0"))),
            collection_filtering=_COLLECTION_FILTERING.get(
                str(item.get("collectionFilterBasedOnUser", "0"))
            ),
            thumb_url=await self._api.asset_url(thumb) if thumb else None,
            art_url=await self._api.asset_url(art) if art else None,
            theme_id=str(theme) if theme else None,
            added_at=parse_utc_datetime(item.get("addedAt")),
        )

    @override
    async def create(
        self, library_id: str, title: str, media_type: MediaType, member_ids: list[str]
    ) -> PlacedCollection:
        uri = await _members_uri(self._api, member_ids)
        return await _create(
            self._provider, library_id, title, media_type, uri=uri, smart=False
        )

    @override
    async def find(self, library_id: str, title: str) -> PlacedCollection | None:
        wanted = title.casefold()
        section_key = self._provider.section_key(library_id)
        for item in await collections_of(self._api, section_key):
            if (item.get("title") or "").casefold() == wanted:
                return PlacedCollection(str(item["ratingKey"]), smart=is_smart(item))
        return None

    @override
    async def delete(self, server_collection_id: str) -> None:
        await self._api.request("DELETE", f"/library/metadata/{server_collection_id}")

    @override
    async def exists(self, server_collection_id: str) -> bool:
        response = await self._api.request(
            "GET", f"/library/metadata/{server_collection_id}", answered={404}
        )
        return response.status_code != HTTPStatus.NOT_FOUND

    @override
    async def member_ids(self, server_collection_id: str) -> list[str]:
        children = await self._api.items(
            f"/library/collections/{server_collection_id}/children", {**KEYS_ONLY}
        )
        return [str(child["ratingKey"]) for child in children]

    @override
    async def set_members(
        self,
        server_collection_id: str,
        server_item_ids: list[str],
        *,
        order: CollectionOrder,
        append: bool = False,
    ) -> MemberWrite:
        """Use Plex's item endpoints; children is a read-only listing."""
        current_ids = await self.member_ids(server_collection_id)
        change = MemberChange.between(current_ids, server_item_ids, append=append)
        wanted = change.wanted
        if change.additions:
            await self._api.request(
                "PUT",
                f"/library/collections/{server_collection_id}/items",
                params={"uri": await _members_uri(self._api, change.additions)},
            )
        for item in change.removals:
            await self._api.request(
                "DELETE", f"/library/collections/{server_collection_id}/items/{item}"
            )
        removed = set(change.removals)
        server_order = [
            *(item for item in current_ids if item not in removed),
            *change.additions,
        ]
        if order not in _SORTS and server_order != wanted:
            settled = longest_ordered_run(server_order, wanted)
            # Each move puts an item after its predecessor, so moving in the
            # wanted order leaves every earlier item where it belongs.
            for position, item in enumerate(wanted):
                if item in settled:
                    continue
                await self._api.request(
                    "PUT",
                    f"/library/collections/{server_collection_id}/items/{item}/move",
                    params={"after": wanted[position - 1]} if position else {},
                )
        return change.write

    @override
    async def update_details(
        self,
        server_collection_id: str,
        library_id: str,
        details: CollectionDetails,
    ) -> None:
        """Edit collection metadata and its library visibility preferences.

        The title is edited through the section, as Plex's own editor does:
        that renames the collection tag its members carry as well, where an
        edit of the metadata item renames the collection alone, and deleting
        it would then leave the members tagged with the old title, from which
        Plex makes the collection again. A section's edits reach only
        collections with items, so an empty one, with no members to retag, is
        edited as a metadata item.

        Plex rejects a smart collection's ``collectionSort`` (its query sorts
        it) and a regular collection's ``collectionFilterBasedOnUser`` with
        400 Bad Request.
        """
        collection_id = server_collection_id
        section_id = self._provider.section_key(library_id)
        title, summary, sort_title = details.title, details.summary, details.sort_title
        fields: dict[str, str | int] = {
            "type": _COLLECTION_TYPE,
            "id": collection_id,
            "includeExternalMedia": 1,
            "title.value": title,
            "title.locked": 1,
            "summary.value": summary,
            "summary.locked": int(bool(summary)),
            "titleSort.value": sort_title,
            "titleSort.locked": int(bool(sort_title)),
        }
        if details.empty:
            await self._api.request(
                "PUT", f"/library/metadata/{collection_id}", params=fields
            )
        else:
            await self._edit_collection_fields(section_id, collection_id, title, fields)
        prefs: dict[str, int] = {"collectionMode": _MODES[details.mode]}
        if not details.smart:
            prefs["collectionSort"] = _SORTS.get(details.order, PLEX_CUSTOM_SORT)
        elif details.filtering is not None:
            prefs["collectionFilterBasedOnUser"] = _FILTERING[details.filtering]
        await self._api.request(
            "PUT",
            f"/library/metadata/{collection_id}/prefs",
            params=prefs,
        )
        if details.empty:
            return
        path = f"/hubs/sections/{section_id}/manage"
        identifier = _collection_hub(section_id, collection_id)
        hub = next(
            (
                row
                for row in await _hubs(self._api, path, metadataItemId=collection_id)
                if row.get("identifier") == identifier
            ),
            None,
        )
        home, shared = details.visible_home, details.visible_shared
        library = details.visible_library
        params: dict[str, int | str] = {"promotedToOwnHome": int(home)}
        if shared or (hub and hub.get("promotedToSharedHome")):
            params["promotedToSharedHome"] = int(shared)
        if library or (hub and hub.get("promotedToRecommended")):
            params["promotedToRecommended"] = int(library)
        if hub:
            # The hub was just read, so a write only follows a change.
            if any(bool(hub.get(key)) != bool(value) for key, value in params.items()):
                await self._api.request("PUT", f"{path}/{identifier}", params=params)
        elif home or shared or library:
            await self._api.request(
                "POST", path, params={**params, "metadataItemId": collection_id}
            )

    async def _edit_collection_fields(
        self,
        section_id: str,
        collection_id: str,
        title: str,
        fields: dict[str, str | int],
    ) -> None:
        """Write collection fields through its section, clearing an orphaned tag.

        Deleting a Plex collection leaves its tag row in SQLite until database
        optimization runs, and renaming another collection to that title
        answers 409 Conflict until the unused tag is cleaned up.
        """
        path = f"/library/sections/{section_id}/all"
        response = await self._api.request("PUT", path, params=fields, answered={409})
        if response.status_code != HTTPStatus.CONFLICT:
            return
        wanted = title.casefold()
        if any(
            str(row.get("ratingKey")) != collection_id
            and (row.get("title") or "").casefold() == wanted
            for row in await collections_of(self._api, section_id)
        ):
            raise self._api.failure(
                httpx2.HTTPStatusError(
                    "409 Conflict", request=response.request, response=response
                )
            )
        await self._api.request(
            "PUT",
            "/library/optimize",
            params={"async": 0},
            timeout=_OPTIMIZE_TIMEOUT,
        )
        await self._api.request("PUT", path, params=fields)

    @override
    async def upload_art(
        self,
        server_collection_id: str,
        art_type: ArtType,
        image_bytes: bytes,
        mime_type: str,
    ) -> None:
        """Upload bytes rather than asking Plex to fetch an arbitrary URL."""
        await self._api.request(
            "POST",
            f"/library/metadata/{server_collection_id}/{ARTWORK_LISTING[art_type]}",
            content=image_bytes,
            headers={"Content-Type": mime_type},
        )

    @override
    async def upload(self, server_item_id: str, mp3_bytes: bytes) -> str:
        await self._api.request(
            "POST",
            f"/library/metadata/{server_item_id}/themes",
            content=mp3_bytes,
            headers={"Content-Type": "audio/mpeg"},
            timeout=300,
        )
        await self._api.unlock(server_item_id, ("theme",))
        theme_id = await self._api.theme_id(server_item_id)
        if not theme_id:
            raise MediaServerError("Plex did not return the uploaded collection theme")
        return theme_id

    @override
    async def delete_theme(self, server_item_id: str) -> None:
        """Delete a collection's theme and unlock the field the deletion locked."""
        await self._api.request("DELETE", f"/library/metadata/{server_item_id}/theme")
        await self._api.unlock(server_item_id, ("theme",))


class PlexSmartCollections(SmartCollections):
    """Plex's filters: smart collections, their values, labels and Home rows."""

    def __init__(self, provider: BaseMediaServerProvider[PlexConnection]) -> None:
        self._provider = provider
        self._api = provider.api

    async def _filter_uri(
        self, library_id: str, media_type: MediaType, filter_query: str
    ) -> str:
        section_key = self._provider.section_key(library_id)
        suffix = f"&{filter_query}" if filter_query else ""
        return await _library_uri(
            self._api,
            f"sections/{section_key}/all?type={PLEX_TYPES[media_type]}{suffix}",
        )

    @override
    async def create(
        self,
        library_id: str,
        title: str,
        media_type: MediaType,
        filter_query: str,
    ) -> PlacedCollection:
        uri = await self._filter_uri(library_id, media_type, filter_query)
        return await _create(
            self._provider, library_id, title, media_type, uri=uri, smart=True
        )

    @override
    async def update_filter(
        self,
        server_collection_id: str,
        library_id: str,
        media_type: MediaType,
        filter_query: str,
    ) -> None:
        await self._api.request(
            "PUT",
            f"/library/collections/{server_collection_id}/items",
            params={
                "uri": await self._filter_uri(library_id, media_type, filter_query)
            },
        )

    @override
    async def filter_of(self, server_collection_id: str) -> str:
        item = await self._api.metadata(server_collection_id)
        content = str((item or {}).get("content") or "")
        if not content:
            raise MediaServerError("Plex returned no filter for the smart collection")
        query = urllib.parse.urlsplit(content).query
        # The section's item type is part of the URI Overture builds, not the filter.
        return urllib.parse.urlencode(
            [
                pair
                for pair in urllib.parse.parse_qsl(query, keep_blank_values=True)
                if pair[0] != "type"
            ],
            quote_via=urllib.parse.quote,
        )

    @override
    async def filter_choices(
        self, library_id: str, media_type: MediaType, field: str
    ) -> list[tuple[str, str]]:
        return await filter_choices(
            self._api, self._provider.section_key(library_id), media_type, field
        )

    @override
    async def item_filter_choices(
        self, server_item_id: str, field: str
    ) -> list[tuple[str, str]]:
        return await item_filter_choices(self._api, server_item_id, field)

    @override
    async def find_matching(
        self, library_id: str, media_type: MediaType, filter_query: str, size: int
    ) -> tuple[int, list[str]]:
        section_key = self._provider.section_key(library_id)
        suffix = f"&{filter_query}" if filter_query else ""
        # httpx replaces a path's query with ``params``, which would drop the
        # filter, so the page bounds join the query here.
        page = plex_page(
            await self._api.get(
                f"/library/sections/{section_key}/all?type={PLEX_TYPES[media_type]}"
                f"&X-Plex-Container-Start=0&X-Plex-Container-Size={size}"
                f"&{urllib.parse.urlencode(KEYS_ONLY)}{suffix}"
            ),
            PLEX_ITEMS,
        )
        return (
            page.total if page.total is not None else len(page.items),
            [str(row["ratingKey"]) for row in page.items],
        )

    @override
    async def order_hubs(
        self, library_id: str, server_collection_ids: Sequence[str]
    ) -> None:
        """Put promoted collections' rows first on Plex's Home, in this order.

        Only a row out of its place moves: after the one before it, or to the
        top as the first.
        """
        section_key = self._provider.section_key(library_id)
        wanted = [_collection_hub(section_key, held) for held in server_collection_ids]
        if not wanted:
            return
        path = f"/hubs/sections/{section_key}/manage"
        shown = [hub.get("identifier") for hub in await _hubs(self._api, path)]
        for position, identifier in enumerate(wanted):
            if shown[position : position + 1] == [identifier]:
                continue
            await self._api.request(
                "PUT",
                f"{path}/{identifier}/move",
                params={"after": wanted[position - 1]} if position else None,
            )
            if identifier in shown:
                shown.remove(identifier)
            shown.insert(position, identifier)

    @override
    async def sync_labels(
        self,
        library_id: str,
        media_type: MediaType,
        label: str,
        *,
        add: Mapping[str, Sequence[str]],
        remove_ids: list[str],
    ) -> None:
        """Add and remove a managed label on items in a Plex section.

        Plex replaces an item's labels with the ``label[i]`` it is sent, so an
        addition resends the labels each item already has; items that share
        them share a request.
        """
        type_num = PLEX_TYPES[media_type]
        section_key = self._provider.section_key(library_id)
        groups: dict[tuple[str, ...], list[str]] = {}
        for item_id, existing in add.items():
            others = {tag for tag in existing if tag.casefold() != label.casefold()}
            kept = tuple(sorted({*others, label}, key=str.casefold))
            groups.setdefault(kept, []).append(item_id)
        for labels, ids in groups.items():
            await self._api.request(
                "PUT",
                f"/library/sections/{section_key}/all",
                params={
                    "type": type_num,
                    "id": ",".join(sorted(ids)),
                    "includeExternalMedia": 1,
                    **{
                        f"label[{index}].tag.tag": tag
                        for index, tag in enumerate(labels)
                    },
                    "label.locked": 1,
                },
            )
        if remove_ids:
            await self._api.request(
                "PUT",
                f"/library/sections/{section_key}/all",
                params={
                    "type": type_num,
                    "id": ",".join(remove_ids),
                    "includeExternalMedia": 1,
                    "label[].tag.tag-": label,
                },
            )


async def _hubs(api: PlexConnection, path: str, **params: str) -> list[dict[str, Any]]:
    """The rows Plex can show on its Home from a section, in their order."""
    return (await api.get(path, params=params)).get("Hub") or []
