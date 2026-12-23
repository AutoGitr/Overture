"""Plex media-server adapter."""

lazy import asyncio
lazy import urllib.parse
lazy from collections.abc import AsyncIterator, Collection, Mapping, Sequence
lazy from datetime import datetime
lazy from functools import partial
lazy from itertools import batched
lazy from typing import ClassVar, Literal, override

lazy from overture.config import MediaServerConfig, Settings
lazy from overture.domain import (
    ArtType,
    CollectionOrder,
    ImageSize,
    MediaType,
    ServerAsset,
    ServerType,
    TermKind,
)
lazy from overture.media_servers.adapters import (
    MAX_SEASONS_PER_SHOW,
    CollectionDetails,
    MemberWrite,
    ProviderImageRequest,
    ServerCollection,
    ServerItem,
    ServerSeason,
    ServerSection,
    ServerWebLinks,
    StreamMetadata,
    audio_layout_label,
    stream_codec_label,
    stream_language_label,
)
lazy from overture.media_servers.base import BaseMediaServerProvider
lazy from overture.media_servers.collections import (
    ServerCollections,
    SmartCollections,
    UploadThemes,
)
lazy from overture.media_servers.errors import MediaServerError
lazy from overture.media_servers.health import MediaServerHealthTracker
lazy from overture.media_servers.plex.client import (
    PLEX_COLLECTION_FILTERING,
    PLEX_COLLECTION_MODES,
    PLEX_COLLECTION_SORTS,
    PLEX_CUSTOM_SORT,
    PlexClient,
    plex_web_link,
)
lazy from overture.media_servers.wire import (
    PlexDirector,
    PlexMedia,
    PlexMetadata,
    PlexStream,
)
lazy from overture.utils.path import server_path
lazy from overture.utils.security import remove_sensitive_url_params
lazy from overture.utils.time import parse_calendar_date, parse_utc_datetime

#: The Plex field that holds each asset, as named by its ``<field>.locked`` flag.
_PLEX_ASSET_FIELD: frozendict[ServerAsset, Literal["thumb", "art", "theme"]] = (
    frozendict(
        {
            ServerAsset.POSTER: "thumb",
            ServerAsset.SEASON_POSTER: "thumb",
            ServerAsset.BACKGROUND: "art",
            ServerAsset.THEME: "theme",
        }
    )
)
#: Collections whose members are read at once: 20 took Plex 1.0 s four at a time,
#: and 3.5 s one by one.
_COLLECTION_READS = 4
#: Plex names its library types as Overture names media types.
_PLEX_MEDIA_TYPES = frozendict(
    {media_type.value: media_type for media_type in MediaType}
)


#: Plex lists a collection's preferences as the numbers it stores.
_PLEX_COLLECTION_MODES = frozendict(
    {str(n): mode for mode, n in PLEX_COLLECTION_MODES.items()}
)
_PLEX_COLLECTION_ORDERS = frozendict(
    {
        **{str(n): order for order, n in PLEX_COLLECTION_SORTS.items()},
        str(PLEX_CUSTOM_SORT): CollectionOrder.CUSTOM,
    }
)
_PLEX_COLLECTION_FILTERING = frozendict(
    {str(n): mode for mode, n in PLEX_COLLECTION_FILTERING.items()}
)


def _art_field(art_type: ArtType) -> Literal["thumb", "art"]:
    """Return the Plex field that holds *art_type*."""
    return "art" if art_type is ArtType.BACKGROUND else "thumb"


def _rating(value: float | None) -> float | None:
    return float(value) if isinstance(value, int | float) else None


def _first_mapping[T](value: list[T] | None) -> T | None:
    return value[0] if value else None


def _plex_location_path(metadata: PlexMetadata) -> str | None:
    """Return the first Plex library location path from item metadata."""
    location = _first_mapping(metadata.get("Location"))
    path = location.get("path") if location else None
    return str(path) if path else None


def _plex_movie_file_parent(metadata: PlexMetadata) -> str | None:
    """Return the parent folder for the first Plex movie part file."""
    media = _first_mapping(metadata.get("Media"))
    part = _first_mapping(media.get("Part")) if media else None
    file_path = part.get("file") if part else None
    return str(server_path(str(file_path)).parent) if file_path else None


def _plex_absolute_url(path: str | None, plex_base: str) -> str | None:
    """Return an absolute, credential-free Plex URL for an image path."""
    if not path:
        return None
    if path.startswith("http"):
        return remove_sensitive_url_params(path)
    if path.startswith("/"):
        return remove_sensitive_url_params(f"{plex_base}{path}")
    return None


def _plex_guids(metadata: PlexMetadata) -> dict[str, str]:
    """Return the external ids Plex reports, keyed by agent."""
    guids: dict[str, str] = {}
    for entry in metadata.get("Guid") or []:
        gid = entry.get("id", "")
        if "://" in gid:
            agent, external_id = gid.split("://", 1)
            guids[agent] = external_id
    return guids


def _plex_tags(tags: list[PlexDirector] | None) -> tuple[str, ...]:
    """The names of a row's tags, such as its genres or actors."""
    return tuple(tag for entry in tags or [] if (tag := entry.get("tag")))


def _record_video_stream(
    meta: StreamMetadata, codec: str | None, stream: PlexStream, text: str
) -> None:
    if codec:
        meta.video_codecs.add(codec)
    trc = (stream.get("colorTrc") or "").casefold()
    dv = "dovi" in text or "dolby vision" in text
    hdr10p = "hdr10+" in text
    if dv or hdr10p or trc in {"smpte2084", "arib-std-b67"} or "hdr" in text:
        meta.hdr = True
    if dv:
        meta.dolby_vision = True
    if hdr10p:
        meta.hdr10_plus = True


def _record_audio_stream(
    meta: StreamMetadata,
    codec: str | None,
    stream: PlexStream,
    text: str,
) -> None:
    if codec:
        meta.audio_codecs.add(codec)
    if lang := stream_language_label(
        stream.get("language"), stream.get("languageCode")
    ):
        meta.audio_languages.add(lang)
    # Plex's filter tests the layout it recorded, so none is guessed from the
    # channel count.
    if layout := audio_layout_label(stream.get("audioChannelLayout")):
        meta.audio_layouts.add(layout)
    if "atmos" in text:
        meta.atmos = True


#: The numbers Plex gives the kinds of stream in a file.
_VIDEO_STREAM, _AUDIO_STREAM, _SUBTITLE_STREAM = 1, 2, 3


def _record_plex_stream(meta: StreamMetadata, stream: PlexStream) -> None:
    """Fold one Plex media stream into *meta*."""
    stream_type = stream.get("streamType")
    codec = stream_codec_label(stream.get("codec"))
    text = " ".join(
        part for part in (stream.get("profile"), stream.get("displayTitle")) if part
    ).casefold()
    if stream_type == _VIDEO_STREAM:
        _record_video_stream(meta, codec, stream, text)
    elif stream_type == _AUDIO_STREAM:
        _record_audio_stream(meta, codec, stream, text)
    elif stream_type == _SUBTITLE_STREAM:
        if codec:
            meta.subtitle_codecs.add(codec)
        if lang := stream_language_label(
            stream.get("language"), stream.get("languageCode")
        ):
            meta.subtitle_languages.add(lang)


def _plex_stream_metadata(media: Sequence[PlexMedia]) -> StreamMetadata:
    """Extract stream codecs, languages, layouts, HDR and size from *media*."""
    meta = StreamMetadata()
    for version in media:
        meta.seen_media = True
        parts = version.get("Part") or []
        version_size = sum(
            size
            for part in parts
            if isinstance((size := part.get("size")), int) and size > 0
        )
        if version_size:
            meta.file_size_bytes = max(meta.file_size_bytes or 0, version_size)
        if isinstance((bitrate := version.get("bitrate")), int) and bitrate > 0:
            meta.bitrate_kbps = max(meta.bitrate_kbps or 0, bitrate)
        if codec := stream_codec_label(version.get("videoCodec")):
            meta.video_codecs.add(codec)
        if codec := stream_codec_label(version.get("audioCodec")):
            meta.audio_codecs.add(codec)
        if "atmos" in (version.get("audioProfile") or "").casefold():
            meta.atmos = True
        vprof = (version.get("videoProfile") or "").casefold()
        if "dovi" in vprof or "dolby vision" in vprof:
            meta.dolby_vision = True
            meta.hdr = True
        streams = [stream for part in parts for stream in (part.get("Stream") or [])]
        for stream in streams:
            _record_plex_stream(meta, stream)
    return meta


def _plex_season(season: PlexMetadata, season_num: int, plex_base: str) -> ServerSeason:
    """Normalize one numbered season row; ``leafCount`` is its episode count."""
    episode_count = season.get("leafCount")
    if episode_count is None:
        raise MediaServerError("Plex returned a season without its episode count")
    return ServerSeason(
        num=season_num,
        title=season.get("title"),
        episode_count=episode_count,
        server_item_id=str(season["ratingKey"]),
        poster_url=_plex_absolute_url(season.get("thumb"), plex_base),
    )


class PlexProvider(BaseMediaServerProvider[PlexClient]):
    """Adapt Plex responses to the shared media-server contract."""

    server_type: ClassVar[ServerType] = ServerType.PLEX
    keeps_collections: ClassVar[bool] = True

    def __init__(
        self,
        *,
        client: PlexClient | None = None,
        server: MediaServerConfig,
        server_id: int,
        app_config: Settings,
        health: MediaServerHealthTracker | None = None,
    ) -> None:
        super().__init__(
            client=client
            or PlexClient(server=server, app_config=app_config, health=health),
            server_id=server_id,
            app_config=app_config,
        )
        self.collections = PlexCollections(self)

    @override
    async def _list_sections(self) -> list[ServerSection]:
        """Return Plex's movie and show sections."""
        return [
            ServerSection(
                key=str(section["key"]),
                title=section.get("title") or str(section["key"]),
                media_type=media_type,
            )
            for section in await self.client.get_sections()
            if (media_type := _PLEX_MEDIA_TYPES.get(section["type"]))
        ]

    @staticmethod
    def _fill_show_details(show: ServerItem, row: PlexMetadata, plex_base: str) -> None:
        """Fill a show's folder and seasons from its full metadata.

        A show's season rows must number its ``childCount``, so a shortened
        list fails the sync instead of dropping seasons.
        """
        seasons = (row.get("Children") or {}).get("Metadata", [])
        if len(seasons) != (row.get("childCount") or 0):
            raise MediaServerError("Plex returned an incomplete season list")
        if len(seasons) > MAX_SEASONS_PER_SHOW:
            raise MediaServerError("Media server returned too many seasons")
        show.folder_path = _plex_location_path(row)
        # A season without a number has none to key it by: 0 is Specials.
        show.seasons = sorted(
            (
                _plex_season(season, season_num, plex_base)
                for season in seasons
                if (season_num := season.get("index")) is not None
            ),
            key=lambda season: season.num,
        )

    @override
    async def _iter_items(
        self, library_ids: list[str] | None, since: datetime | None
    ) -> AsyncIterator[list[ServerItem]]:
        """Normalize bounded pages from the full metadata of their items.

        A poll drops unchanged items first, so it reads the metadata of the
        items it reports and no others.
        """
        plex_base = await self.client.base_url()
        for section in await self.select_sections(library_ids):
            show = section.media_type is MediaType.SHOW
            in_progress = (
                await self.client.get_in_progress_shows(section.key)
                if show
                else set[str]()
            )
            resolutions = (
                await self.client.get_show_resolutions(section.key) if show else {}
            )
            stream_metadata = (
                await self.client.get_show_stream_metadata(section.key) if show else {}
            )

            item = partial(
                _to_server_item,
                media_type=section.media_type,
                library_id=section.library_id,
                plex_base=plex_base,
                in_progress=in_progress,
            )

            async for page in self.client.iter_section_items(section.key):
                keys = [
                    listed.id
                    for listed in map(item, page)
                    if self.changed_since(listed, since)
                ]
                if not keys:
                    continue
                rows = {
                    str(row["ratingKey"]): row
                    for row in await self.client.get_full_metadata(keys, children=show)
                }
                batch: list[ServerItem] = []
                for key in keys:
                    row = rows.get(key)
                    if row is None:
                        raise MediaServerError("Plex did not return a listed item")
                    full = item(row)
                    if show:
                        self._fill_show_details(full, row, plex_base)
                        full.resolutions = tuple(sorted(resolutions.get(key, ())))
                        meta = stream_metadata.get(key)
                        if meta is None and (
                            row.get("leafCount")
                            or any(s.episode_count for s in full.seasons)
                        ):
                            meta = StreamMetadata(seen_media=True)
                        if meta is not None:
                            meta.apply_to(full, movie=False)
                    batch.append(full)
                yield batch

    @override
    async def refresh_item(
        self, item_id: str, *, unlock: Collection[ServerAsset]
    ) -> None:
        """Unlock the fields holding *unlock*, then refresh the item.

        Plex locks a field once it is edited or deleted, and a refresh leaves a
        locked field as it is, so only the fields being fixed are unlocked.
        """
        await self.client.refresh_item(
            item_id, unlock={_PLEX_ASSET_FIELD[asset] for asset in unlock}
        )

    @override
    async def web_links(self) -> ServerWebLinks:
        """Return Plex web links, through plex.tv when the server is known there."""
        machine_id = await self.client.get_machine_identifier()
        return ServerWebLinks(
            item=plex_web_link("metadata", machine_id, server=self.server),
            collection=plex_web_link("collections", machine_id, server=self.server),
        )

    @override
    async def build_provider_art_request(
        self, server_item_id: str, art_type: ArtType, size: ImageSize | None
    ) -> ProviderImageRequest:
        path = f"/library/metadata/{server_item_id}/{_art_field(art_type)}"
        return await self._path_request(path, art_type, size)

    async def _path_request(
        self, path: str, art_type: ArtType, size: ImageSize | None
    ) -> ProviderImageRequest:
        """Return a Plex image request, through the transcoder when sized."""
        plex_base = await self.client.base_url()
        headers = self.client.auth_headers
        if size is None:
            return ProviderImageRequest(url=f"{plex_base}{path}", headers=headers)
        # The transcoder fills a box, so it gets the slot's shape (16:9 or 2:3).
        return ProviderImageRequest(
            url=f"{plex_base}/photo/:/transcode",
            headers=headers,
            params={
                "url": path,
                "width": str(art_type.display_width),
                "height": str(art_type.display_height),
                "minSize": "1",
                "upscale": "0",
            },
        )

    @override
    async def build_collection_image_request(
        self,
        server_item_id: str,
        art_type: ArtType,
        size: ImageSize | None,
        *,
        current_url: str,
    ) -> ProviderImageRequest:
        """Request the image Plex lists; a generated poster is only a composite.

        ``/library/metadata/{id}/thumb`` answers 404 for a collection whose
        poster Plex composes from its members.
        """
        parsed = urllib.parse.urlsplit(current_url)
        path = urllib.parse.urlunsplit(("", "", parsed.path, parsed.query, ""))
        return await self._path_request(path, art_type, size)

    @override
    async def get_active_art_url(self, server_id: str, art_type: ArtType) -> str | None:
        """Return the currently selected Plex artwork URL."""
        return await self.client.get_art_url(server_id, _art_field(art_type))

    @override
    async def get_collection_image_url(
        self, server_collection_id: str, art_type: ArtType
    ) -> str | None:
        """Return the collection's listed image, which changes with each upload."""
        return await self.get_active_art_url(server_collection_id, art_type)

    @override
    async def delete_art(self, server_id: str, art_type: ArtType) -> None:
        await self.client.delete_art(server_id, _art_field(art_type))

    @override
    async def delete_theme(self, server_item_id: str, theme_id: str | None) -> None:
        """Delete the Plex theme attached to an item."""
        await self.client.delete_theme(server_item_id)

    @override
    async def get_credits(
        self, server_item_ids: list[str]
    ) -> dict[str, dict[TermKind, tuple[str, ...]]]:
        """Return nothing: Plex lists a title's credits with the title."""
        return {}


class PlexCollections(ServerCollections):
    """Plex's collections, in its movie and show libraries."""

    def __init__(self, provider: PlexProvider) -> None:
        super().__init__(
            themes=PlexCollectionThemes(provider.client),
            smart=PlexSmartCollections(provider),
        )
        self._provider = provider
        self._client = provider.client

    @override
    async def list_all(self) -> list[ServerCollection]:
        """Return the collections of every movie and show library."""
        listed = [
            (item, section)
            for section in await self._provider.get_sections()
            for item in await self._client.get_collections(section.key)
        ]
        return [
            collection
            for batch in batched(listed, _COLLECTION_READS, strict=False)
            for collection in await asyncio.gather(
                *(
                    _server_collection(self._client, item, section)
                    for item, section in batch
                )
            )
        ]

    @override
    async def create(
        self, library_id: str, title: str, media_type: MediaType, member_ids: list[str]
    ) -> ServerCollection:
        item = await self._client.create_collection(
            self._provider.section_key(library_id), title, media_type, member_ids
        )
        return await _server_collection(
            self._client, item, _section(self._provider, library_id, media_type)
        )

    @override
    async def find(
        self, library_id: str, title: str, media_type: MediaType
    ) -> ServerCollection | None:
        wanted = title.casefold()
        item = next(
            (
                item
                for item in await self._client.get_collections(
                    self._provider.section_key(library_id)
                )
                if (item.get("title") or "").casefold() == wanted
            ),
            None,
        )
        if item is None:
            return None
        return await _server_collection(
            self._client, item, _section(self._provider, library_id, media_type)
        )

    @override
    async def delete(self, server_collection_id: str) -> None:
        await self._client.delete_collection(server_collection_id)

    @override
    async def exists(self, server_collection_id: str) -> bool:
        return await self._client.has_metadata(server_collection_id)

    @override
    async def update_details(
        self,
        server_collection_id: str,
        library_id: str,
        details: CollectionDetails,
    ) -> None:
        await self._client.update_collection_details(
            server_collection_id, self._provider.section_key(library_id), details
        )

    @override
    async def member_ids(self, server_collection_id: str) -> list[str]:
        return await self._client.get_collection_member_ids(server_collection_id)

    @override
    async def set_members(
        self,
        server_collection_id: str,
        server_item_ids: list[str],
        *,
        order: CollectionOrder,
        append: bool = False,
    ) -> MemberWrite:
        return await self._client.set_collection_members(
            server_collection_id, server_item_ids, order, append=append
        )

    @override
    async def upload_art(
        self,
        server_collection_id: str,
        art_type: ArtType,
        image_bytes: bytes,
        mime_type: str,
    ) -> None:
        await self._client.upload_collection_art(
            server_collection_id, art_type, image_bytes, mime_type
        )


class PlexSmartCollections(SmartCollections):
    """Plex's filters: smart collections, their values, labels and Home rows."""

    def __init__(self, provider: PlexProvider) -> None:
        self._provider = provider
        self._client = provider.client

    @override
    async def create(
        self,
        library_id: str,
        title: str,
        media_type: MediaType,
        filter_query: str,
    ) -> ServerCollection:
        item = await self._client.create_smart_collection(
            self._provider.section_key(library_id), title, media_type, filter_query
        )
        return await _server_collection(
            self._client, item, _section(self._provider, library_id, media_type)
        )

    @override
    async def update_filter(
        self,
        server_collection_id: str,
        library_id: str,
        media_type: MediaType,
        filter_query: str,
    ) -> None:
        await self._client.update_smart_collection_filter(
            server_collection_id,
            self._provider.section_key(library_id),
            media_type,
            filter_query,
        )

    @override
    async def filter_of(self, server_collection_id: str) -> str:
        item = await self._client.get_metadata(server_collection_id)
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
        return await self._client.get_filter_choices(
            self._provider.section_key(library_id), media_type, field
        )

    @override
    async def item_filter_choices(
        self, server_item_id: str, field: str
    ) -> list[tuple[str, str]]:
        return await self._client.get_item_filter_choices(server_item_id, field)

    @override
    async def find_matching(
        self, library_id: str, media_type: MediaType, filter_query: str, size: int
    ) -> tuple[int, list[str]]:
        return await self._client.find_matching(
            self._provider.section_key(library_id), media_type, filter_query, size
        )

    @override
    async def order_hubs(
        self, library_id: str, server_collection_ids: Sequence[str]
    ) -> None:
        await self._client.order_collection_hubs(
            self._provider.section_key(library_id), server_collection_ids
        )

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
        await self._client.sync_item_labels(
            self._provider.section_key(library_id),
            media_type,
            label,
            add=add,
            remove_ids=remove_ids,
        )


class PlexCollectionThemes(UploadThemes):
    """Plex keeps a collection's theme as an uploaded MP3."""

    def __init__(self, client: PlexClient) -> None:
        self._client = client

    @override
    async def upload(self, server_item_id: str, mp3_bytes: bytes) -> str:
        """Upload an MP3 as a Plex collection theme."""
        return await self._client.upload_collection_theme(server_item_id, mp3_bytes)

    @override
    async def delete(self, server_item_id: str) -> None:
        """Delete a Plex collection theme."""
        await self._client.delete_collection_theme(server_item_id)


async def _server_collection(
    client: PlexClient, item: PlexMetadata, section: ServerSection
) -> ServerCollection:
    rating_key = str(item["ratingKey"])
    thumb, art, theme = item.get("thumb"), item.get("art"), item.get("theme")
    raw_smart = item.get("smart")
    is_smart = str(raw_smart) in {"1", "true", "True"}
    return ServerCollection(
        id=rating_key,
        title=item.get("title") or "",
        member_ids=tuple(await client.get_collection_member_ids(rating_key)),
        media_type=section.media_type,
        library_id=section.library_id,
        summary=item.get("summary") or None,
        sort_title=item.get("titleSort") or None,
        smart=is_smart,
        collection_mode=_PLEX_COLLECTION_MODES.get(
            str(item.get("collectionMode", "-1"))
        ),
        order_type=_PLEX_COLLECTION_ORDERS.get(str(item.get("collectionSort", "0"))),
        collection_filtering=_PLEX_COLLECTION_FILTERING.get(
            str(item.get("collectionFilterBasedOnUser", "0"))
        ),
        thumb_url=await client.asset_url(thumb) if thumb else None,
        art_url=await client.asset_url(art) if art else None,
        theme_id=str(theme) if theme else None,
        added_at=parse_utc_datetime(item.get("addedAt")),
    )


def _section(
    provider: PlexProvider, library_id: str, media_type: MediaType
) -> ServerSection:
    """The library a collection was just made in, as far as it is needed."""
    return ServerSection(
        key=provider.section_key(library_id),
        title="",
        media_type=media_type,
        library_id=library_id,
    )


def _to_server_item(
    metadata: PlexMetadata,
    *,
    media_type: MediaType,
    library_id: str,
    plex_base: str,
    in_progress: Collection[str],
) -> ServerItem:
    """Normalize one Plex row, without a show's folder or seasons.

    *in_progress* holds the shows with a partly played episode.
    """
    rating_key = str(metadata.get("ratingKey", ""))
    movie = media_type is MediaType.MOVIE
    media = metadata.get("Media") or []
    duration_ms = metadata.get("duration")
    # Plex leaves out zero counts and offsets.
    plays = metadata.get("viewCount") or 0
    leaves = metadata.get("leafCount") or 0
    server_item = ServerItem(
        id=rating_key,
        title=metadata.get("title", ""),
        sort_title=metadata.get("titleSort") or None,
        year=metadata.get("year"),
        media_type=media_type,
        guids=_plex_guids(metadata),
        poster_url=_plex_absolute_url(metadata.get("thumb"), plex_base),
        background_url=_plex_absolute_url(metadata.get("art"), plex_base),
        library_id=library_id,
        folder_path=(
            _plex_location_path(metadata) or _plex_movie_file_parent(metadata)
            if movie
            else None
        ),
        credits={
            TermKind.DIRECTOR: _plex_tags(metadata.get("Director")),
            TermKind.ACTOR: _plex_tags(metadata.get("Role")),
            TermKind.WRITER: _plex_tags(metadata.get("Writer")),
            TermKind.PRODUCER: _plex_tags(metadata.get("Producer")),
        },
        studio=metadata.get("studio") or None,
        genres=_plex_tags(metadata.get("Genre")),
        countries=_plex_tags(metadata.get("Country")),
        labels=_plex_tags(metadata.get("Label")),
        content_rating=metadata.get("contentRating") or None,
        edition=(metadata.get("editionTitle") or None) if movie else None,
        # A movie comes in each of its versions' resolutions; a show's
        # episodes are read for the whole section.
        resolutions=tuple(
            dict.fromkeys(
                resolution
                for version in media
                if (resolution := version.get("videoResolution"))
            )
        )
        if movie
        else (),
        critic_rating=_rating(metadata.get("rating")),
        audience_rating=_rating(metadata.get("audienceRating")),
        user_rating=_rating(metadata.get("userRating")),
        duration_seconds=int(duration_ms // 1000)
        if isinstance(duration_ms, int) and duration_ms > 0
        else None,
        plays=plays,
        last_played_at=parse_utc_datetime(metadata.get("lastViewedAt")),
        # Plex's unwatched filter matches shows with any unwatched episode.
        unplayed=plays == 0
        if movie
        else (metadata.get("viewedLeafCount") or 0) < leaves,
        in_progress=(metadata.get("viewOffset") or 0) > 0
        if movie
        else rating_key in in_progress,
        release_date=parse_calendar_date(metadata.get("originallyAvailableAt")),
        versions=(len(media) or None) if movie else None,
        server_added_at=parse_utc_datetime(metadata.get("addedAt")),
        server_updated_at=parse_utc_datetime(metadata.get("updatedAt")),
    )
    if movie:
        _plex_stream_metadata(media).apply_to(server_item, movie=True)
    return server_item
