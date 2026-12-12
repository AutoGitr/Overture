"""Jellyfin API client and shared MediaBrowser operations."""

lazy import base64
lazy import operator
lazy from collections import Counter, defaultdict
lazy from collections.abc import AsyncIterator
lazy from dataclasses import dataclass, field
lazy from itertools import batched
lazy from pathlib import PurePath, PurePosixPath, PureWindowsPath
lazy from typing import Any, ClassVar, override
lazy from urllib.parse import urlencode

lazy import httpx2
lazy from pydantic import TypeAdapter

lazy from ...catalog_contract.contract import canonical_art_url
lazy from ...domain import ArtType, CollectionOrder, MediaType
lazy from ...schemas.art import ArtCandidate
lazy from ...utils.art_urls import art_preview_url, art_source_label
lazy from ..adapters import (
    CollectionDetails,
    ItemIdentity,
    MemberWrite,
    ServerTheme,
    StreamMetadata,
    audio_layout_label,
    stream_codec_label,
    stream_language_label,
    video_resolution,
)
lazy from ..errors import MediaServerError
lazy from ..http_client import MediaServerHttpClient
lazy from ..wire import (
    MEDIA_BROWSER_SECTION_LIST,
    MediaBrowserImage,
    MediaBrowserItem,
    MediaBrowserSection,
    MediaBrowserStream,
    media_browser_items,
    media_browser_page,
    media_browser_server_id,
    media_browser_users,
    parse_wire,
    remote_images_page,
    wire_object,
)

#: The MediaBrowser image type that holds each art type.
IMAGE_TYPES = frozendict(
    {  # pyright: ignore[reportCallIssue] -- stale frozendict stub
        ArtType.POSTER: "Primary",
        ArtType.SEASON_POSTER: "Primary",
        ArtType.BACKGROUND: "Backdrop",
    }
)
#: The library collection type that holds each media type.
COLLECTION_TYPES = frozendict({MediaType.MOVIE: "movies", MediaType.SHOW: "tvshows"})  # pyright: ignore[reportCallIssue] -- stale frozendict stub
#: The item type a library of each media type lists.
ITEM_TYPES = frozendict({MediaType.MOVIE: "Movie", MediaType.SHOW: "Series"})  # pyright: ignore[reportCallIssue] -- stale frozendict stub
_ITEM = TypeAdapter(MediaBrowserItem)
_IMAGES = TypeAdapter(list[MediaBrowserImage])


@dataclass(slots=True)
class EpisodeTally:
    """What the episodes under a library or show say of their seasons and shows."""

    #: How many episodes each season holds, by season ID.
    per_season: Counter[str] = field(default_factory=Counter[str])
    #: The resolutions each show's episodes come in, by show ID.
    resolutions: dict[str, set[str]] = field(default_factory=dict[str, set[str]])
    #: Aggregated audio/subtitle/codec/HDR/Atmos metadata per show ID.
    stream_metadata: dict[str, StreamMetadata] = field(
        default_factory=lambda: defaultdict(StreamMetadata)
    )


def _record_mediabrowser_stream(
    meta: StreamMetadata, stream: MediaBrowserStream
) -> None:
    """Fold one Jellyfin or Emby media stream into *meta*."""
    kind = stream.get("Type")
    codec = stream_codec_label(stream.get("Codec"))
    text = " ".join(
        part
        for part in (
            stream.get("Profile"),
            stream.get("DisplayTitle"),
            stream.get("Title"),
        )
        if part
    ).casefold()
    if kind == "Video":
        if codec:
            meta.video_codecs.add(codec)
        _record_mediabrowser_video_flags(meta, stream, text)
    elif kind == "Audio":
        if codec:
            meta.audio_codecs.add(codec)
        if lang := stream_language_label(
            stream.get("DisplayLanguage"), stream.get("Language")
        ):
            meta.audio_languages.add(lang)
        if layout := audio_layout_label(
            stream.get("ChannelLayout"), stream.get("Channels")
        ):
            meta.audio_layouts.add(layout)
        if (
            stream.get("AudioSpatialFormat") or ""
        ).casefold() == "dolbyatmos" or "atmos" in text:
            meta.atmos = True
    elif kind == "Subtitle":
        if codec:
            meta.subtitle_codecs.add(codec)
        if lang := stream_language_label(
            stream.get("DisplayLanguage"), stream.get("Language")
        ):
            meta.subtitle_languages.add(lang)


def _record_mediabrowser_video_flags(
    meta: StreamMetadata, stream: MediaBrowserStream, text: str
) -> None:
    vrange = (stream.get("VideoRange") or "").casefold()
    vrtype = (stream.get("VideoRangeType") or "").casefold()
    ext = (stream.get("ExtendedVideoType") or "").casefold()
    trc = (stream.get("ColorTransfer") or "").casefold()
    dv = (
        stream.get("DvProfile") is not None
        or "dovi" in vrtype
        or "dolbyvision" in vrtype
        or "dolbyvision" in ext
        or "dovi" in vrange
        or "dolby vision" in text
    )
    hdr10p = (
        bool(stream.get("Hdr10PlusPresentFlag"))
        or "hdr10plus" in vrtype
        or "hdr10plus" in ext
        or "hdr10+" in text
    )
    labelled = any(label and label != "sdr" for label in (vrange, vrtype))
    hdr_transfer = trc in {"smpte2084", "arib-std-b67"} or ext in {
        "hdr10",
        "hdr10plus",
        "hyperloggamma",
        "dolbyvision",
    }
    if dv or hdr10p or labelled or hdr_transfer or "hdr" in text:
        meta.hdr = True
    if dv:
        meta.dolby_vision = True
    if hdr10p:
        meta.hdr10_plus = True


def mediabrowser_stream_metadata(item: MediaBrowserItem) -> StreamMetadata:
    """Extract stream codecs, languages, layouts, dynamic range, size and bitrate."""
    meta = StreamMetadata()
    sources = item.get("MediaSources") or []
    streams = [
        stream for source in sources for stream in (source.get("MediaStreams") or [])
    ] or (item.get("MediaStreams") or [])
    if sources or streams:
        meta.seen_media = True
    sizes = [
        size
        for source in sources
        if isinstance((size := source.get("Size")), int) and size > 0
    ]
    if sizes:
        meta.file_size_bytes = max(sizes)
    bitrates = [
        bitrate // 1000
        for source in sources
        if isinstance((bitrate := source.get("Bitrate")), int) and bitrate > 0
    ]
    if bitrates:
        meta.bitrate_kbps = max(bitrates)
    for stream in streams:
        _record_mediabrowser_stream(meta, stream)
    return meta


def _server_path(path: str) -> PurePath:
    """Return a path as the server spells it, which may be a Windows one."""
    return PureWindowsPath(path) if "\\" in path else PurePosixPath(path)


def provider_ids(item: MediaBrowserItem) -> dict[str, str]:
    """Return an item's external IDs, keyed by lowercase provider name."""
    return {
        key.lower(): str(value)
        for key, value in (item.get("ProviderIds") or {}).items()
    }


class JellyfinClient(MediaServerHttpClient):
    """Interface to the Jellyfin Media Server API."""

    _PAGE_PARAMETERS: ClassVar[tuple[str, str]] = ("startIndex", "limit")
    # Each page re-runs the whole query: 16,571 episodes took 14 s in pages of
    # 100 and 0.6 s unpaged, while parsing costs about 4 KB per row. 5000 rows
    # stay near unpaged speed with a bounded page.
    _PAGE_SIZE: ClassVar[int] = 5000
    # Ids per People lookup; the batch size did not change the time measured.
    _PEOPLE_BATCH: ClassVar[int] = 100
    # Ids per collection creation or membership write, which carries them in
    # the query string. A 32-character ID spells 35 with its encoded comma, so
    # 200 fit the 8 KiB request line Kestrel accepts by default; more fail
    # with 414.
    _MEMBER_BATCH: ClassVar[int] = 200
    #: Item fields a library listing asks for. People is resolved per credit on
    #: the server, so listings carry only the movie Etag (its DateLastSaved) and
    #: get_people fetches on change.
    _ITEM_FIELDS: ClassVar[str] = (
        "Genres,ProviderIds,Path,Studios,DateCreated,DateLastMediaAdded,"
        "Tags,ProductionLocations,Width,SortName,MediaSources"
    )
    #: Lists a library's titles each on its own. With grouping into
    #: collections on, Jellyfin lists a collection in place of its titles,
    #: as if it were one of them.
    _UNGROUPED: ClassVar[dict[str, str]] = {"collapseBoxSetItems": "false"}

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
        return self._client_factory(
            base_url=self.api_base_url,
            verify=self.server.verify_tls_for(),
            headers={**self.auth_headers, "Accept": "application/json"},
        )

    async def get_sections(self) -> list[MediaBrowserSection]:
        """Return the server's libraries.

        Raises:
            MediaServerError: Two libraries share an ID.
        """
        sections = parse_wire(
            MEDIA_BROWSER_SECTION_LIST, await self._get("/Library/VirtualFolders")
        )
        if len({section["ItemId"] for section in sections}) != len(sections):
            raise MediaServerError("Media server returned duplicate library IDs")
        return sections

    def _section_item_params(self, section_id: str, item_type: str) -> dict[str, str]:
        return self.query_params(
            parentId=section_id,
            fields=f"{self._ITEM_FIELDS},Etag"
            if item_type == "Movie"
            else self._ITEM_FIELDS,
            includeItemTypes=item_type,
            recursive="true",
            enableImages="true",
            enableImageTypes="Primary,Backdrop",
            imageTypeLimit="1",
            enableUserData="false",
            **self._UNGROUPED,
        )

    def _season_params(self, parent_id: str) -> dict[str, str]:
        # ChildCount and RecursiveItemCount need a user, so episodes are counted.
        return self.query_params(
            parentId=parent_id,
            includeItemTypes="Season",
            recursive="true",
            enableImages="true",
            enableImageTypes="Primary",
            imageTypeLimit="1",
            enableUserData="false",
        )

    def _episode_params(self, parent_id: str) -> dict[str, str]:
        return self.query_params(
            parentId=parent_id,
            includeItemTypes="Episode",
            fields="Width,MediaSources",
            recursive="true",
            enableImages="false",
            enableUserData="false",
        )

    async def _items(self, path: str, params: dict[str, str]) -> list[MediaBrowserItem]:
        return await self._pages(
            path,
            params=params,
            parse=media_browser_page,
            identity=operator.itemgetter("Id"),
        )

    def _item_pages(
        self, params: dict[str, str]
    ) -> AsyncIterator[list[MediaBrowserItem]]:
        """Yield validated pages of one large ``/Items`` listing."""
        return self._page_batches(
            "/Items",
            params=params,
            parse=media_browser_page,
            identity=operator.itemgetter("Id"),
            track_all_ids=False,
            require_total=True,
        )

    def iter_section_items(
        self, section_id: str, item_type: str
    ) -> AsyncIterator[list[MediaBrowserItem]]:
        """Yield validated media pages without retaining the whole section."""
        return self._item_pages(self._section_item_params(section_id, item_type))

    def iter_seasons(self, parent_id: str) -> AsyncIterator[list[MediaBrowserItem]]:
        """Yield the season rows under a library or show, in one listing."""
        return self._item_pages(self._season_params(parent_id))

    async def tally_episodes(self, parent_id: str) -> EpisodeTally:
        """Tally the episodes with a file under a library or show.

        Episodes are counted by season, and resolutions and stream metadata are
        aggregated per show. The server can also list missing and unaired
        episodes, as Jellyfin's TheTVDB plugin adds them; those are virtual.
        """
        tally = EpisodeTally()
        async for page in self._item_pages(self._episode_params(parent_id)):
            for episode in page:
                if episode.get("LocationType") == "Virtual":
                    continue
                if season_id := episode.get("SeasonId"):
                    tally.per_season[season_id] += 1
                if show_id := episode.get("SeriesId"):
                    if resolution := video_resolution(episode.get("Width")):
                        tally.resolutions.setdefault(show_id, set()).add(resolution)
                    episode_meta = mediabrowser_stream_metadata(episode)
                    if episode_meta.seen_media:
                        tally.stream_metadata[show_id].merge(episode_meta)
        return tally

    async def get_boxsets(self) -> list[MediaBrowserItem]:
        """Return every collection (BoxSet) with its folder and provider IDs."""
        return await self._items(
            "/Items",
            self.query_params(
                includeItemTypes="BoxSet",
                recursive="true",
                fields="Genres,ProviderIds,Path,DateCreated,Overview",
                enableImages="true",
                enableImageTypes="Primary,Backdrop",
                imageTypeLimit="1",
                enableUserData="false",
            ),
        )

    async def get_boxset_member_ids(self, boxset_id: str) -> list[str]:
        """Return the IDs of the items a BoxSet holds."""
        children = await self._items(
            "/Items",
            self.query_params(
                parentId=boxset_id,
                **await self._member_reader(),
                enableImages="false",
                enableUserData="false",
            ),
        )
        return [child["Id"] for child in children]

    async def _member_reader(self) -> dict[str, str]:
        """Who a BoxSet's items are listed to.

        Jellyfin 12 lists them only to a user, and an API key has none, so they
        are asked for as an administrator, who sees every library.
        """
        return {"userId": await self._administrator()}

    async def _administrator(self) -> str:
        """The ID of a user who sees every library, fetched once."""

        async def fetch() -> str:
            admin = next(
                (
                    user
                    for user in media_browser_users(await self._get("/Users"))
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

        return await self._cache.get_or_compute(("administrator",), fetch)

    async def get_people(self, item_ids: list[str]) -> list[MediaBrowserItem]:
        """Return the given items with only their credited people."""
        items: list[MediaBrowserItem] = []
        for batch in batched(item_ids, self._PEOPLE_BATCH, strict=False):
            items += await self._items(
                "/Items",
                self.query_params(
                    ids=",".join(batch),
                    fields="People",
                    enableImages="false",
                    enableUserData="false",
                ),
            )
        return items

    @override
    async def find_item_id(self, item: ItemIdentity) -> str | None:
        """Find an item by its external IDs, memoized per item identity."""
        wanted = {
            key: str(value)
            for key, value in (
                ("tmdb", item.tmdb_id),
                ("tvdb", item.tvdb_id),
                ("imdb", item.imdb_id),
            )
            if value is not None
        }
        if not wanted:
            return None
        return await self._cache.get_or_compute(
            ("find_item", item.media_type, *sorted(wanted.items())),
            self._find_item_id,
            MediaType(item.media_type),
            item.title,
            wanted,
        )

    async def _find_item_id(
        self, media_type: MediaType, title: str, wanted: dict[str, str]
    ) -> str | None:
        """Search the item's title and match the results by external ID."""
        for metadata in await self._items(
            "/Items",
            self.query_params(
                searchTerm=title,
                includeItemTypes=ITEM_TYPES[media_type],
                recursive="true",
                fields="ProviderIds",
                enableImages="false",
                enableUserData="false",
                **self._UNGROUPED,
            ),
        ):
            ids = provider_ids(metadata)
            if any(ids.get(key) == value for key, value in wanted.items()):
                return metadata["Id"]
        return None

    @override
    async def find_season_id(self, show_id: str, season_num: int) -> str | None:
        for season in media_browser_items(await self._get(f"/Shows/{show_id}/Seasons")):
            if season.get("IndexNumber") == season_num:
                return season["Id"]
        return None

    async def get_active_image_url(self, item_id: str, art_type: ArtType) -> str | None:
        """Return the URL of the image the server shows for the item, if any."""
        path = f"/Items/{item_id}/Images/{IMAGE_TYPES[art_type]}"
        response = await self._request("HEAD", path, answered={404})
        return None if response.status_code == 404 else self.api_url(path)

    @override
    async def get_art_candidates(
        self, item_id: str, art_type: ArtType
    ) -> list[ArtCandidate]:
        return await self._cache.get_or_compute(
            ("art", item_id, art_type),
            self._get_art_candidates,
            item_id,
            art_type,
        )

    async def _get_art_candidates(
        self, item_id: str, art_type: ArtType
    ) -> list[ArtCandidate]:
        images = await self._pages(
            f"/Items/{item_id}/RemoteImages",
            params=self.query_params(
                type=IMAGE_TYPES[art_type], includeAllLanguages="true"
            ),
            parse=remote_images_page,
            identity=None,
        )
        results: list[ArtCandidate] = []
        seen: set[str] = set()
        for image in images:
            try:
                url = canonical_art_url(image["Url"])
            except ValueError:
                continue
            if url in seen:
                continue
            seen.add(url)
            results.append(
                ArtCandidate(
                    url=url,
                    preview_url=art_preview_url(url, art_type)
                    or image.get("ThumbnailUrl")
                    or url,
                    width=image.get("Width") or 0,
                    height=image.get("Height") or 0,
                    source=art_source_label(url),
                )
            )
        return results

    async def refresh_item(self, item_id: str) -> None:
        """Ask the server to read the item's metadata and images again."""
        await self._request(
            "POST",
            f"/Items/{item_id}/Refresh",
            params=self.query_params(
                metadataRefreshMode="FullRefresh", imageRefreshMode="FullRefresh"
            ),
            idempotent=True,
        )

    async def has_item(self, item_id: str) -> bool:
        """Whether the server still holds the item."""
        found = media_browser_items(
            await self._get(
                "/Items",
                params=self.query_params(
                    ids=item_id, enableImages="false", enableUserData="false"
                ),
            )
        )
        return any(row["Id"] == item_id for row in found)

    async def get_item(self, item_id: str) -> MediaBrowserItem:
        """Return the item with the fields a listing reads."""
        return parse_wire(_ITEM, await self._item_details(item_id))

    async def _item_details(self, item_id: str) -> dict[str, Any]:
        """One item with the fields a listing reads.

        Asked as a query by ID: Jellyfin 12 refuses ``/Items/{id}`` without a
        user, which an API key has none of.
        """
        data = wire_object(
            await self._get(
                "/Items",
                params=self.query_params(ids=item_id, fields=self._ITEM_FIELDS),
            )
        )
        rows: list[dict[str, Any]] = data.get("Items") or []
        if len(rows) != 1 or rows[0].get("Id") != item_id:
            raise MediaServerError(f"{self.server.title} did not return item {item_id}")
        return rows[0]

    async def _theme_items(self, item_id: str) -> list[MediaBrowserItem]:
        return media_browser_items(
            await self._get(
                f"/Items/{item_id}/ThemeSongs",
                params=self.query_params(inheritFromParent="false"),
            )
        )

    @override
    async def get_theme_songs(self, item_id: str) -> list[ServerTheme]:
        """Return the item's theme songs with the file each one plays."""
        results: list[ServerTheme] = []
        for theme in await self._theme_items(item_id):
            ticks = theme.get("RunTimeTicks")
            if ticks is None:
                ticks = (await self.get_item(theme["Id"])).get("RunTimeTicks")
            results.append(
                ServerTheme(
                    id=theme["Id"],
                    title=theme.get("Name") or "theme",
                    path=theme.get("Path"),
                    duration=ticks / 10_000_000 if ticks is not None else None,
                )
            )
        return results

    async def delete_item(self, item_id: str) -> None:
        """Delete the item from the server."""
        await self._request("DELETE", f"/Items/{item_id}")

    async def drop_downloaded_backdrops(self, item_id: str) -> None:
        """Delete the backdrops the server keeps outside the item's folder.

        A refresh adds the backdrops beside the media after the ones the item
        already has, so the one it shows stays the first the server
        downloaded. Those live in the server's metadata folder and can be
        downloaded again; files beside the media are left alone.
        """
        item = await self.get_item(item_id)
        if not (path := item.get("Path")):
            return
        media = _server_path(path)
        folder = media if item.get("IsFolder") else media.parent
        images = parse_wire(_IMAGES, await self._get(f"/Items/{item_id}/Images"))
        downloaded = sorted(
            (
                image.get("ImageIndex") or 0
                for image in images
                if image["ImageType"] == "Backdrop"
                and (kept := image.get("Path"))
                and not _server_path(kept).is_relative_to(folder)
            ),
            reverse=True,
        )
        # Deleting one moves those after it up, so the last goes first.
        for index in downloaded:
            await self._request(
                "DELETE",
                f"/Items/{item_id}/Images/Backdrop/{index}",
                answered={404},
            )

    async def delete_image(self, item_id: str, art_type: ArtType) -> None:
        """Delete an item's first image of the art type; a saved file goes with it."""
        await self._request(
            "DELETE",
            f"/Items/{item_id}/Images/{IMAGE_TYPES[art_type]}",
            answered={404},
        )

    @override
    async def test_connection(self) -> bool:
        try:
            return bool(media_browser_server_id(await self._get("/System/Info")))
        except MediaServerError:
            return False

    async def create_collection(
        self, title: str, member_ids: list[str]
    ) -> tuple[str, list[str]]:
        """Create a locked BoxSet holding the first batch of ``member_ids``.

        Returns its ID and the members it holds.

        It is one request, so the server makes the BoxSet or not; the members
        past the batch the request line holds are for the membership write
        that follows. Emby refuses a BoxSet made without items, so
        ``member_ids`` are never empty. The BoxSet is locked from birth: the
        server refreshes a new one at once, and an unlocked one takes the name,
        overview and art of the TMDB collection its name matches best, so
        "Foreign" would become "The Foreign Exchange Student Collection".
        Locking it as it is made locks no member.
        """
        first = member_ids[: self._MEMBER_BATCH]
        response = await self._request(
            "POST",
            "/Collections",
            params=self.query_params(name=title, ids=",".join(first), isLocked="true"),
        )
        value = wire_object(self._json(response))
        if not isinstance(value.get("Id"), str) or not value["Id"]:
            raise MediaServerError("Media server did not return the new collection ID")
        return str(value["Id"]), first

    async def set_collection_members(
        self, collection_id: str, member_ids: list[str], *, append: bool = False
    ) -> MemberWrite:
        """Apply only additions and removals to a BoxSet."""
        current_ids = await self.get_boxset_member_ids(collection_id)
        current = set(current_ids)
        if append:
            requested = set(member_ids)
            member_ids = [
                *member_ids,
                *(identity for identity in current_ids if identity not in requested),
            ]
        wanted = set(member_ids)
        additions, removals = sorted(wanted - current), sorted(current - wanted)
        await self._change_members("POST", collection_id, additions)
        await self._change_members("DELETE", collection_id, removals)
        return MemberWrite(member_ids, len(additions), len(removals))

    async def _change_members(
        self, method: str, collection_id: str, member_ids: list[str]
    ) -> None:
        """Add (``POST``) or remove (``DELETE``) BoxSet members in batches.

        Each batch is retried like a read, as a member already added or
        removed is left as it is.
        """
        for batch in batched(member_ids, self._MEMBER_BATCH, strict=False):
            await self._request(
                method,
                f"/Collections/{collection_id}/Items",
                params=self.query_params(ids=",".join(batch)),
                idempotent=True,
            )

    async def update_collection_details(
        self, collection_id: str, details: CollectionDetails
    ) -> None:
        """Send the details a BoxSet keeps, in the complete DTO the server requires.

        A BoxSet keeps no mode, visibility or filtering. The fields Overture
        writes are locked, so a metadata refresh never takes the name or
        overview of the TMDB collection the title resembles. Only fields are
        locked: changing the item's own lock locks or unlocks every item the
        BoxSet holds as well. An empty summary is handed back to the server,
        unlocked.
        """
        item = await self.collection_metadata(collection_id)
        held: list[str] = item.get("LockedFields") or []
        overview = (
            "Overview" in held if details.summary is None else bool(details.summary)
        )
        if details.summary is not None:
            item["Overview"] = details.summary
        item.update(
            Name=details.title,
            DisplayOrder="PremiereDate"
            if details.order is CollectionOrder.RELEASE_ASC
            else "SortName",
            LockedFields=[
                *(field for field in held if field not in {"Name", "Overview"}),
                "Name",
                *(["Overview"] if overview else []),
            ],
        )
        if details.sort_title is not None:
            self._set_sort_title(item, details.sort_title)
        # The whole item is sent, so sending it again changes nothing more.
        await self._request(
            "POST", f"/Items/{collection_id}", json=item, idempotent=True
        )

    @staticmethod
    def _set_sort_title(details: dict[str, Any], sort_title: str) -> None:
        """Set or, when empty, release the sort title in an item update.

        Jellyfin keeps a forced sort name through refreshes and refuses
        ``SortName`` as a locked field.
        """
        details["ForcedSortName"] = sort_title or None

    async def upload_collection_art(
        self, collection_id: str, art_type: ArtType, image_bytes: bytes, mime_type: str
    ) -> None:
        """MediaBrowser accepts base64 image data with the original image type.

        Backdrops are indexed, so index 0 replaces the backdrop the BoxSet
        shows instead of appending behind one it already holds.
        """
        image_type = IMAGE_TYPES[art_type]
        slot = f"{image_type}/0" if art_type is ArtType.BACKGROUND else image_type
        await self._request(
            "POST",
            f"/Items/{collection_id}/Images/{slot}",
            content=base64.b64encode(image_bytes),
            headers={"Content-Type": mime_type},
        )

    async def collection_metadata(self, collection_id: str) -> dict[str, Any]:
        """Read the collection as the server's metadata editor does, every field kept.

        An update replaces the item with what it sends, so it starts from this:
        its locks among it. An update without ``LockData`` would unlock the
        collection and, with it, every item it holds.
        """
        item = wire_object(await self._editor_item(collection_id))
        if item.get("Id") != collection_id or "LockData" not in item:
            raise MediaServerError(
                f"{self.server.title} did not return collection {collection_id} "
                "whole, so it is left as it is"
            )
        return item

    async def _editor_item(self, item_id: str) -> object:
        """One item with every field, as a user who sees every library reads it."""
        return await self._get(
            f"/Items/{item_id}", params={"userId": await self._administrator()}
        )
