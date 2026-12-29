"""Plex media-server adapter."""

lazy import asyncio
lazy import logging
lazy import urllib.parse
lazy from collections.abc import AsyncIterator, Collection
lazy from datetime import datetime
lazy from functools import partial
lazy from typing import ClassVar, Literal, override

lazy import httpx2

lazy from overture.config import MediaServerConfig, Settings
lazy from overture.domain import (
    ArtType,
    ImageSize,
    MediaType,
    ServerAsset,
    ServerType,
    TermKind,
)
lazy from overture.integrations.http import create_client
lazy from overture.media_servers.adapters import (
    MAX_SEASONS_PER_SHOW,
    ServerItem,
    ServerSeason,
    ServerSection,
    ServerTheme,
    ServerWebLinks,
    StreamMetadata,
    audio_layout_label,
    stream_language_label,
)
lazy from overture.media_servers.base import BaseMediaServerProvider
lazy from overture.media_servers.errors import MediaServerError
lazy from overture.media_servers.plex.collections import PlexCollections
lazy from overture.media_servers.plex.connection import ARTWORK_LISTING, PlexConnection
lazy from overture.media_servers.plex.filters import (
    KEYS_ONLY,
    in_progress_shows,
    show_streams,
)
lazy from overture.media_servers.wire import (
    PLEX_ARTWORK,
    PLEX_ITEMS,
    PLEX_SECTIONS,
    PlexDirector,
    PlexMedia,
    PlexMetadata,
    plex_items,
)
lazy from overture.schemas.art import ArtCandidate
lazy from overture.utils.art_urls import (
    art_preview_url,
    art_source_label,
    public_art_url,
)
lazy from overture.utils.image_fetch import RemoteImageError, sniff_image_size
lazy from overture.utils.path import server_path
lazy from overture.utils.security import remove_sensitive_url_params
lazy from overture.utils.time import parse_calendar_date, parse_utc_datetime

logger = logging.getLogger(__name__)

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
#: Plex names its library types as Overture names media types.
_PLEX_MEDIA_TYPES = frozendict(
    {media_type.value: media_type for media_type in MediaType}
)

#: How long a host may stay silent while a candidate is measured: a listing
#: waits for every one, and shows an image without its size too.
_SIZE_TIMEOUT_SECONDS = 5.0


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


#: The kind of stream Plex means by each number.
_STREAM_TYPES = frozendict({1: "video", 2: "audio", 3: "subtitle"})


def _movie_streams(media: list[PlexMedia]) -> StreamMetadata | None:
    """What a movie's versions are, where Plex says."""
    if not media:
        return None
    streams = StreamMetadata(
        file_size_bytes=max(
            sum(part.get("size") or 0 for part in version.get("Part") or [])
            for version in media
        )
        or None,
        bitrate_kbps=max(version.get("bitrate") or 0 for version in media) or None,
    )
    for version in media:
        streams.add(TermKind.RESOLUTION, version.get("videoResolution"))
        streams.record(
            "video",
            codec=version.get("videoCodec"),
            labels=[version.get("videoProfile")],
        )
        streams.record(
            "audio",
            codec=version.get("audioCodec"),
            labels=[version.get("audioProfile")],
        )
        for part in version.get("Part") or []:
            for stream in part.get("Stream") or []:
                streams.record(
                    _STREAM_TYPES.get(stream.get("streamType") or 0, ""),
                    codec=stream.get("codec"),
                    language=stream_language_label(
                        stream.get("language"), stream.get("languageCode")
                    ),
                    # Plex's filter tests the layout it recorded, so none is
                    # guessed from the channel count.
                    layout=audio_layout_label(stream.get("audioChannelLayout")),
                    labels=(
                        stream.get("profile"),
                        stream.get("displayTitle"),
                        stream.get("colorTrc"),
                    ),
                )
    return streams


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


class PlexProvider(BaseMediaServerProvider[PlexConnection]):
    """Adapt Plex responses to the shared media-server contract."""

    server_type: ClassVar[ServerType] = ServerType.PLEX

    def __init__(
        self,
        server: MediaServerConfig,
        *,
        server_id: int,
        app_config: Settings,
        transport: httpx2.AsyncBaseTransport | None = None,
    ) -> None:
        super().__init__(
            PlexConnection(server, transport=transport), server_id=server_id
        )
        self.collections = PlexCollections(self)
        self._app_config = app_config
        #: Credential-free client shared by public image probes.
        self._public_images = create_client(transport=transport)

    @override
    async def close(self) -> None:
        await super().close()
        await self._public_images.aclose()

    @override
    async def _list_sections(self) -> list[ServerSection]:
        """Return Plex's movie and show sections."""
        return [
            ServerSection(
                key=str(section["key"]),
                title=section.get("title") or str(section["key"]),
                media_type=media_type,
            )
            for section in await self.api.pages(
                "/library/sections/all", PLEX_SECTIONS, identity="key", key="Directory"
            )
            if (media_type := _PLEX_MEDIA_TYPES.get(section["type"]))
        ]

    async def _section_pages(
        self, section_key: str
    ) -> AsyncIterator[list[PlexMetadata]]:
        """Yield validated media pages without retaining the whole section.

        Plex builds each response on one thread, so four pages in flight
        listed 3,758 movies in 0.9 s against 1.5 s one page at a time.
        """
        async for page in self.api.page_batches(
            f"/library/sections/{section_key}/all",
            PLEX_ITEMS,
            identity="ratingKey",
            params={"includeGuids": 1},
            snapshot=True,
            prefetch=4,
        ):
            yield page

    async def _full_metadata(
        self, rating_keys: list[str], *, children: bool
    ) -> list[PlexMetadata]:
        """Return the full metadata of up to a page of items in one request.

        Section listings shorten tag lists (genres, countries, cast) and leave
        out producers, labels and show folders; the metadata carries them all
        with the item's GUIDs, and with *children* a show's season rows too.
        """
        return plex_items(
            await self.api.get(
                f"/library/metadata/{','.join(rating_keys)}",
                params={"includeChildren": 1} if children else None,
            )
        )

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
        plex_base = await self.api.base_url()
        for section in await self.select_sections(library_ids):
            show = section.media_type is MediaType.SHOW
            in_progress = (
                await in_progress_shows(self.api, section.key) if show else set[str]()
            )
            streams = await show_streams(self.api, section.key) if show else {}

            item = partial(
                _to_server_item,
                media_type=section.media_type,
                library_id=section.library_id,
                plex_base=plex_base,
                in_progress=in_progress,
            )

            async for page in self._section_pages(section.key):
                keys = [
                    listed.id
                    for listed in map(item, page)
                    if self.changed_since(listed, since)
                ]
                if not keys:
                    continue
                rows = {
                    str(row["ratingKey"]): row
                    for row in await self._full_metadata(keys, children=show)
                }
                batch: list[ServerItem] = []
                for key in keys:
                    row = rows.get(key)
                    if row is None:
                        raise MediaServerError("Plex did not return a listed item")
                    full = item(row)
                    if show:
                        self._fill_show_details(full, row, plex_base)
                        full.streams = streams.get(key) or (
                            StreamMetadata() if row.get("leafCount") else None
                        )
                    batch.append(full)
                yield batch

    @override
    async def refresh_item(
        self, item_id: str, *, unlock: Collection[ServerAsset]
    ) -> None:
        """Unlock the fields holding *unlock*, then refresh the item.

        Plex locks a field once it is edited or deleted, and a refresh leaves a
        locked field as it is, so only the fields being fixed are unlocked. It
        picks up an item's local artwork and theme only once its poster listing
        has been read, as its metadata editor does; without that read, the
        refresh leaves a missing or uploaded asset in place. Reading the theme
        or background listing instead does not help.
        """
        await self.api.request(
            "GET", f"/library/metadata/{item_id}/posters", answered={404}
        )
        await self.api.unlock(item_id, {_PLEX_ASSET_FIELD[asset] for asset in unlock})
        await self.api.request(
            "PUT", f"/library/metadata/{item_id}/refresh", idempotent=True
        )

    @override
    async def web_links(self) -> ServerWebLinks:
        """Return Plex web links, through plex.tv, where the server is known."""
        link = (
            f"https://app.plex.tv/desktop/#!/server/{await self.api.machine_id()}"
            "/details?key=%2Flibrary%2F{}%2F{{id}}"
        )
        return ServerWebLinks(
            item=link.format("metadata"), collection=link.format("collections")
        )

    @override
    async def item_image_url(
        self, server_item_id: str, art_type: ArtType, size: ImageSize | None
    ) -> str:
        path = f"/library/metadata/{server_item_id}/{_art_field(art_type)}"
        return await self._image_url(path, art_type, size)

    async def _image_url(
        self, path: str, art_type: ArtType, size: ImageSize | None
    ) -> str:
        """Return the URL of the image at *path*, through the transcoder when sized."""
        plex_base = await self.api.base_url()
        if size is None:
            return f"{plex_base}{path}"
        # The transcoder fills a box, so it gets the slot's shape (16:9 or 2:3).
        query = urllib.parse.urlencode(
            {
                "url": path,
                "width": art_type.display_width,
                "height": art_type.display_height,
                "minSize": 1,
                "upscale": 0,
            }
        )
        return f"{plex_base}/photo/:/transcode?{query}"

    @override
    async def collection_image_url(
        self,
        server_item_id: str,
        art_type: ArtType,
        size: ImageSize | None,
        *,
        current_url: str,
    ) -> str:
        """Return the image Plex lists; a generated poster is only a composite.

        ``/library/metadata/{id}/thumb`` answers 404 for a collection whose
        poster Plex composes from its members.
        """
        parsed = urllib.parse.urlsplit(current_url)
        prefix = urllib.parse.urlsplit(await self.api.base_url()).path
        path = urllib.parse.urlunsplit(
            ("", "", parsed.path.removeprefix(prefix), parsed.query, "")
        )
        return await self._image_url(path, art_type, size)

    @override
    async def current_image_url(
        self, server_item_id: str, art_type: ArtType
    ) -> str | None:
        field = _art_field(art_type)
        metadata = await self.api.metadata(server_item_id, include_fields=field)
        url = metadata.get(field) if metadata else None
        return await self.api.asset_url(url) if url else None

    @override
    async def find_season_id(self, server_item_id: str, season_num: int) -> str | None:
        for season in await self.api.items(
            f"/library/metadata/{server_item_id}/children", {**KEYS_ONLY}
        ):
            if season.get("index") == season_num:
                return str(season["ratingKey"])
        return None

    @override
    async def _list_art(
        self, server_item_id: str, art_type: ArtType
    ) -> list[ArtCandidate]:
        raw_items = await self.api.pages(
            f"/library/metadata/{server_item_id}/{ARTWORK_LISTING[art_type]}",
            PLEX_ARTWORK,
            identity=None,
            params={"includeFields": "key,thumb,width,height"},
        )

        results: list[ArtCandidate] = []
        seen: set[str] = set()
        dns_cache: dict[str, asyncio.Task[bool]] = {}
        for raw in raw_items:
            key = raw.get("key", "") or raw.get("thumb", "")
            if not key:
                continue
            url = await public_art_url(
                key, dns_cache=dns_cache, app_config=self._app_config
            )
            if url is None or url in seen:
                continue
            seen.add(url)
            results.append(
                ArtCandidate(
                    url=url,
                    preview_url=art_preview_url(url, art_type) or url,
                    width=raw.get("width") or 0,
                    height=raw.get("height") or 0,
                    source=art_source_label(url),
                )
            )

        missing_sizes = [result for result in results if not result.area]
        if not missing_sizes:
            return results
        sniff_slots = asyncio.Semaphore(16)
        sniffer = self._public_images

        async def _get_size(candidate: ArtCandidate) -> None:
            async with sniff_slots:
                try:
                    candidate.width, candidate.height = await sniff_image_size(
                        candidate.url, sniffer, request_timeout=_SIZE_TIMEOUT_SECONDS
                    )
                except RemoteImageError as exc:
                    # Without its size the image is still one to choose.
                    logger.debug("Could not measure an artwork candidate: %s", exc)

        await asyncio.gather(*(_get_size(result) for result in missing_sizes))
        return results

    @override
    async def _list_themes(self, server_item_id: str) -> list[ServerTheme]:
        """Return the item's theme, if any, with the URL that serves its file.

        The URL leaves out the version segment of the ``theme`` field: Plex
        serves the same file either way, and requests with the segment
        coincided with "Time value greater than duration" in its log.
        """
        theme_id = await self.api.theme_id(server_item_id)
        if not theme_id:
            return []
        url = await self.api.asset_url(f"/library/metadata/{server_item_id}/theme")
        return [ServerTheme(id=theme_id, url=url)]

    @override
    async def delete_art(self, server_id: str, art_type: ArtType) -> None:
        """Delete the poster or background of an item, season or collection.

        Plex locks the field it deletes; unlocked, its next refresh fills it
        with Plex's own art, as Jellyfin's and Emby's refreshes do theirs.
        """
        field = _art_field(art_type)
        await self.api.request("DELETE", f"/library/metadata/{server_id}/{field}")
        await self.api.unlock(server_id, (field,))

    @override
    async def delete_theme(self, server_item_id: str, theme_id: str | None) -> None:
        """Delete the item's theme; Plex locks the field until it is unlocked."""
        await self.api.request("DELETE", f"/library/metadata/{server_item_id}/theme")

    @override
    async def get_credits(
        self, server_item_ids: list[str]
    ) -> dict[str, dict[TermKind, tuple[str, ...]]]:
        """Return nothing: Plex lists a title's credits with the title."""
        return {}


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
    return ServerItem(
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
        # A show's episodes are read for the whole section.
        streams=_movie_streams(media) if movie else None,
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
