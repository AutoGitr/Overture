"""Jellyfin media-server adapter, and the MediaBrowser behaviour Emby shares."""

lazy from collections import Counter, defaultdict
lazy from collections.abc import AsyncIterator, Collection, Iterable
lazy from dataclasses import replace
lazy from datetime import datetime
lazy from itertools import batched
lazy from typing import ClassVar, override

lazy import httpx2
lazy from pydantic import TypeAdapter

lazy from overture.catalog_contract.contract import canonical_art_url
lazy from overture.config import MediaServerConfig, Settings
lazy from overture.domain import (
    ArtType,
    ImageSize,
    MediaType,
    ServerAsset,
    ServerType,
    TermKind,
)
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
    video_resolution,
)
lazy from overture.media_servers.base import BaseMediaServerProvider
lazy from overture.media_servers.errors import MediaServerError
lazy from overture.media_servers.jellyfin.collections import JellyfinCollections
lazy from overture.media_servers.jellyfin.connection import (
    IMAGE_TYPES,
    JellyfinConnection,
    provider_ids,
)
lazy from overture.media_servers.wire import (
    MEDIA_BROWSER_ITEMS,
    MEDIA_BROWSER_SECTIONS,
    REMOTE_IMAGES,
    MediaBrowserImage,
    MediaBrowserItem,
    MediaBrowserPerson,
    MediaBrowserSection,
    media_browser_items,
    media_browser_page,
    parse_wire,
)
lazy from overture.schemas.art import ArtCandidate
lazy from overture.utils.art_urls import art_preview_url, art_source_label
lazy from overture.utils.path import server_path
lazy from overture.utils.time import parse_calendar_date, parse_utc_datetime

#: The library collection type that holds each media type.
_COLLECTION_TYPES = frozendict({MediaType.MOVIE: "movies", MediaType.SHOW: "tvshows"})
#: The item type a library of each media type lists.
ITEM_TYPES = frozendict({MediaType.MOVIE: "Movie", MediaType.SHOW: "Series"})
_IMAGES = TypeAdapter(list[MediaBrowserImage])
#: The media type each supported library collection type holds.
_COLLECTION_MEDIA_TYPES = frozendict(
    {collection: media_type for media_type, collection in _COLLECTION_TYPES.items()}
)


#: What MediaBrowser calls each credit's person type.
_PERSON_TYPES: frozendict[TermKind, str] = frozendict(
    {
        TermKind.DIRECTOR: "Director",
        TermKind.ACTOR: "Actor",
        TermKind.WRITER: "Writer",
        TermKind.PRODUCER: "Producer",
    }
)


def _people(people: list[MediaBrowserPerson], role: str) -> tuple[str, ...]:
    """The names of the people credited in *role*, in credit order."""
    return tuple(
        name
        for person in people
        if person.get("Type") == role and (name := person.get("Name"))
    )


def _media_browser_item_folder(
    metadata: MediaBrowserItem, media_type: MediaType
) -> str | None:
    """Return the artwork directory represented by a MediaBrowser item path."""
    raw_path = metadata.get("Path")
    if not raw_path:
        return None

    path = str(raw_path)
    if media_type is not MediaType.MOVIE or metadata.get("IsFolder", False):
        return path
    return str(server_path(path).parent)


def _one_per_number(seasons: Iterable[ServerSeason]) -> list[ServerSeason]:
    """Return one season per number, in the order the numbers are first listed.

    Jellyfin and Emby can list two seasons of a show under one number, such as
    an empty one beside the one holding the episodes. The one with the most
    episodes, the first of equals, stands for the number and counts them all.
    """
    by_number: dict[int, list[ServerSeason]] = {}
    for season in seasons:
        by_number.setdefault(season.num, []).append(season)
    return [
        replace(
            max(listed, key=lambda season: season.episode_count),
            episode_count=sum(season.episode_count for season in listed),
        )
        for listed in by_number.values()
    ]


def file_streams(item: MediaBrowserItem) -> StreamMetadata | None:
    """What the files of a movie or an episode are, where the server says."""
    sources = item.get("MediaSources")
    if not sources:
        return None
    streams = StreamMetadata(
        file_size_bytes=max(source.get("Size") or 0 for source in sources) or None,
        bitrate_kbps=max(source.get("Bitrate") or 0 for source in sources) // 1000
        or None,
    )
    streams.add(TermKind.RESOLUTION, video_resolution(item.get("Width")))
    for source in sources:
        for stream in source.get("MediaStreams") or []:
            streams.record(
                (stream.get("Type") or "").casefold(),
                codec=stream.get("Codec"),
                language=stream_language_label(
                    stream.get("DisplayLanguage"), stream.get("Language")
                ),
                layout=audio_layout_label(
                    stream.get("ChannelLayout"), stream.get("Channels")
                ),
                labels=(
                    stream.get("Profile"),
                    stream.get("DisplayTitle"),
                    stream.get("Title"),
                    stream.get("ColorTransfer"),
                    stream.get("VideoRange"),
                    stream.get("VideoRangeType"),
                    stream.get("ExtendedVideoType"),
                    stream.get("AudioSpatialFormat"),
                    None if stream.get("DvProfile") is None else "Dolby Vision",
                    "HDR10+" if stream.get("Hdr10PlusPresentFlag") else None,
                ),
            )
    return streams


class JellyfinProvider(BaseMediaServerProvider[JellyfinConnection]):
    """Adapt Jellyfin responses to the shared media-server contract."""

    server_type: ClassVar[ServerType] = ServerType.JELLYFIN
    collections_span_libraries: ClassVar[bool] = True
    _CONNECTION: ClassVar[type[JellyfinConnection]] = JellyfinConnection
    _COLLECTIONS: ClassVar[type[JellyfinCollections]] = JellyfinCollections
    #: Lists a library's titles each on its own. With grouping into
    #: collections on, Jellyfin lists a collection in place of its titles,
    #: as if it were one of them.
    _UNGROUPED: ClassVar[dict[str, str]] = {"collapseBoxSetItems": "false"}
    #: What a listing of theme songs asks for besides the songs.
    _THEME_FIELDS: ClassVar[dict[str, str]] = {}
    # Ids per People lookup, and the seconds one may take. The server resolves
    # every credit before it answers, and long-running shows have hundreds each:
    # 25 shows took one server up to 29 s.
    _PEOPLE_BATCH: ClassVar[int] = 25
    _PEOPLE_TIMEOUT: ClassVar[float] = 100

    def __init__(
        self,
        server: MediaServerConfig,
        *,
        server_id: int,
        app_config: Settings,  # ruff: ignore[unused-method-parameter] -- every provider is built alike
        transport: httpx2.AsyncBaseTransport | None = None,
    ) -> None:
        super().__init__(
            self._CONNECTION(server, transport=transport), server_id=server_id
        )
        self.collections = self._COLLECTIONS(self.api)

    async def _library_rows(self) -> list[MediaBrowserSection]:
        """Return the server's libraries.

        Raises:
            MediaServerError: Two libraries share an ID.
        """
        rows = parse_wire(
            MEDIA_BROWSER_SECTIONS, await self.api.get("/Library/VirtualFolders")
        )
        if len({row["ItemId"] for row in rows}) != len(rows):
            raise MediaServerError("Media server returned duplicate library IDs")
        return rows

    @override
    async def _list_sections(self) -> list[ServerSection]:
        """Return the server's movie and show libraries."""
        return [
            ServerSection(
                key=section["ItemId"],
                title=section.get("Name") or section["ItemId"],
                media_type=media_type,
            )
            for section in await self._library_rows()
            if (
                media_type := _COLLECTION_MEDIA_TYPES.get(
                    section.get("CollectionType") or ""
                )
            )
        ]

    async def _show_details(
        self, parent_id: str
    ) -> tuple[dict[str, list[ServerSeason]], dict[str, StreamMetadata]]:
        """Read each show's seasons and streams under a library or show.

        Episodes are counted by season, and their streams noted by show. The
        server can also list missing and unaired episodes, as Jellyfin's TheTVDB
        plugin adds them; those are virtual.
        """
        rows: dict[str, list[MediaBrowserItem]] = {}
        seen: set[str] = set()
        # ChildCount and RecursiveItemCount need a user, so episodes are counted.
        async for page in self.api.snapshot(
            parentId=parent_id,
            includeItemTypes="Season",
            recursive="true",
            enableImages="true",
            enableImageTypes="Primary",
            imageTypeLimit="1",
            enableUserData="false",
        ):
            for season in page:
                show_id = season.get("SeriesId")
                if not show_id or season["Id"] in seen:
                    raise MediaServerError(
                        "Media server returned an invalid season listing"
                    )
                seen.add(season["Id"])
                show_seasons = rows.setdefault(show_id, [])
                if len(show_seasons) >= MAX_SEASONS_PER_SHOW:
                    raise MediaServerError("Media server returned too many seasons")
                show_seasons.append(season)
        if not rows:
            return {}, {}
        episodes: Counter[str] = Counter()
        streams: dict[str, StreamMetadata] = defaultdict(StreamMetadata)
        async for page in self.api.snapshot(
            parentId=parent_id,
            includeItemTypes="Episode",
            fields="Width,MediaSources",
            recursive="true",
            enableImages="false",
            enableUserData="false",
        ):
            for episode in page:
                if episode.get("LocationType") == "Virtual":
                    continue
                if season_id := episode.get("SeasonId"):
                    episodes[season_id] += 1
                if (show_id := episode.get("SeriesId")) and (
                    files := file_streams(episode)
                ):
                    streams[show_id].merge(files)
        # A season the server could not number, such as "Season Unknown" for
        # episodes it could not place, has no number to key it by: 0 is Specials.
        return {
            show_id: _one_per_number(
                ServerSeason(
                    num=season_num,
                    title=season.get("Name") or None,
                    episode_count=episodes[season["Id"]],
                    server_item_id=season["Id"],
                    poster_url=self.api.image_url(season, ArtType.SEASON_POSTER),
                )
                for season in show_seasons
                if (season_num := season.get("IndexNumber")) is not None
            )
            for show_id, show_seasons in rows.items()
        }, streams

    def _to_server_item(
        self,
        metadata: MediaBrowserItem,
        *,
        media_type: MediaType,
        library_id: str,
    ) -> ServerItem:
        """Normalize one item, without its seasons, into a ServerItem."""
        studios = metadata.get("Studios") or []
        etag = metadata.get("Etag")
        movie = media_type is MediaType.MOVIE
        if not etag:
            raise MediaServerError("Media server returned a title without an Etag")
        community_rating = metadata.get("CommunityRating")
        critic_rating = metadata.get("CriticRating")
        runtime_ticks = metadata.get("RunTimeTicks")
        return ServerItem(
            id=metadata["Id"],
            title=metadata.get("Name") or "",
            sort_title=metadata.get("SortName") or None,
            year=metadata.get("ProductionYear"),
            media_type=media_type,
            guids=provider_ids(metadata),
            poster_url=self.api.image_url(metadata, ArtType.POSTER),
            background_url=self.api.image_url(metadata, ArtType.BACKGROUND),
            library_id=library_id,
            folder_path=_media_browser_item_folder(metadata, media_type),
            credits_etag=etag,
            studio=studios[0].get("Name") if studios else None,
            genres=tuple(metadata.get("Genres") or []),
            countries=tuple(metadata.get("ProductionLocations") or []),
            labels=tuple(metadata.get("Tags") or ())
            or tuple(
                name
                for tag in metadata.get("TagItems") or ()
                if (name := tag.get("Name"))
            ),
            content_rating=metadata.get("OfficialRating") or None,
            # A show's episodes are read with its seasons.
            streams=file_streams(metadata) if movie else None,
            # Critic ratings are percentages; Overture rates out of ten like Plex.
            critic_rating=float(critic_rating) / 10
            if isinstance(critic_rating, int | float)
            else None,
            audience_rating=float(community_rating)
            if isinstance(community_rating, int | float)
            else None,
            duration_seconds=int(runtime_ticks // 10_000_000)
            if isinstance(runtime_ticks, int) and runtime_ticks > 0
            else None,
            release_date=parse_calendar_date(metadata.get("PremiereDate")),
            server_added_at=parse_utc_datetime(metadata.get("DateCreated")),
            server_updated_at=parse_utc_datetime(
                metadata.get("DateLastMediaAdded") or metadata.get("DateModified")
            ),
        )

    @override
    async def _iter_items(
        self, library_ids: list[str] | None, since: datetime | None
    ) -> AsyncIterator[list[ServerItem]]:
        """Normalize validated section pages, reading seasons once per section.

        A full listing reads every season of a section in one listing; a poll
        reads the seasons of each changed show only.
        """
        for section in await self.select_sections(library_ids):
            show = section.media_type is MediaType.SHOW
            seasons, streams = (
                await self._show_details(section.key)
                if show and since is None
                else ({}, {})
            )
            async for page in self.api.snapshot(
                parentId=section.key,
                fields=self.api.ITEM_FIELDS,
                includeItemTypes=ITEM_TYPES[section.media_type],
                recursive="true",
                enableImages="true",
                enableImageTypes="Primary,Backdrop",
                imageTypeLimit="1",
                enableUserData="false",
                **self._UNGROUPED,
            ):
                batch = [
                    item
                    for item in (
                        self._to_server_item(
                            metadata,
                            media_type=section.media_type,
                            library_id=section.library_id,
                        )
                        for metadata in page
                    )
                    if self.changed_since(item, since)
                ]
                if show:
                    for item in batch:
                        if since is not None:
                            seasons, streams = await self._show_details(item.id)
                        item.seasons = seasons.pop(item.id, [])
                        item.streams = streams.pop(item.id, None)
                if batch:
                    yield batch

    @override
    async def get_credits(
        self, server_item_ids: list[str]
    ) -> dict[str, dict[TermKind, tuple[str, ...]]]:
        """Return the people credited in each listed title."""
        credited: dict[str, dict[TermKind, tuple[str, ...]]] = {}
        for batch in batched(server_item_ids, self._PEOPLE_BATCH, strict=False):
            found = await self.api.get(
                "/Items",
                params=self.api.query_params(
                    ids=",".join(batch),
                    fields="People",
                    enableImages="false",
                    enableUserData="false",
                ),
                timeout=self._PEOPLE_TIMEOUT,
            )
            for item in media_browser_page(found, MEDIA_BROWSER_ITEMS).items:
                credited[item["Id"]] = {
                    kind: _people(item.get("People") or [], role)
                    for kind, role in _PERSON_TYPES.items()
                }
        return credited

    @override
    async def find_season_id(self, server_item_id: str, season_num: int) -> str | None:
        for season in media_browser_items(
            await self.api.get(f"/Shows/{server_item_id}/Seasons")
        ):
            if season.get("IndexNumber") == season_num:
                return season["Id"]
        return None

    @override
    async def refresh_item(
        self, item_id: str, *, unlock: Collection[ServerAsset]
    ) -> None:
        """Refresh an item, so a replaced background is the one it shows.

        MediaBrowser servers lock no fields a refresh replaces.
        """
        if ServerAsset.BACKGROUND in unlock:
            await self._drop_downloaded_backdrops(item_id)
        await self.api.request(
            "POST",
            f"/Items/{item_id}/Refresh",
            params=self.api.query_params(
                metadataRefreshMode="FullRefresh", imageRefreshMode="FullRefresh"
            ),
            idempotent=True,
        )

    async def _drop_downloaded_backdrops(self, item_id: str) -> None:
        """Delete the backdrops the server keeps outside the item's folder.

        A refresh adds the backdrops beside the media after the ones the item
        already has, so the one it shows stays the first the server
        downloaded. Those live in the server's metadata folder and can be
        downloaded again; files beside the media are left alone.
        """
        item = await self.api.item(item_id)
        if not (path := item.get("Path")):
            return
        media = server_path(path)
        folder = media if item.get("IsFolder") else media.parent
        images = parse_wire(_IMAGES, await self.api.get(f"/Items/{item_id}/Images"))
        downloaded = sorted(
            (
                image.get("ImageIndex") or 0
                for image in images
                if image["ImageType"] == "Backdrop"
                and (kept := image.get("Path"))
                and not server_path(kept).is_relative_to(folder)
            ),
            reverse=True,
        )
        # Deleting one moves those after it up, so the last goes first.
        for index in downloaded:
            await self.api.request(
                "DELETE",
                f"/Items/{item_id}/Images/Backdrop/{index}",
                answered={404},
            )

    @override
    async def web_links(self) -> ServerWebLinks:
        """Return Jellyfin web links, which open items and collections alike."""
        link = f"{self.api.web_base_url}/web/index.html#!/details?id={{id}}"
        return ServerWebLinks(item=link, collection=link)

    @override
    async def item_image_url(
        self, server_item_id: str, art_type: ArtType, size: ImageSize | None
    ) -> str:
        """Return an image's URL, scaled by the server when sized."""
        params = (
            {}
            if size is None
            else {"maxWidth": str(art_type.display_width), "quality": "90"}
        )
        return self.api.api_url(
            f"/Items/{server_item_id}/Images/{IMAGE_TYPES[art_type]}", **params
        )

    @override
    async def collection_image_url(
        self,
        server_item_id: str,
        art_type: ArtType,
        size: ImageSize | None,
        *,
        current_url: str,
    ) -> str:
        """Return a BoxSet's image as any item's: by its ID, not its address."""
        return await self.item_image_url(server_item_id, art_type, size)

    @override
    async def current_image_url(
        self, server_item_id: str, art_type: ArtType
    ) -> str | None:
        item = await self.api.find(server_item_id)
        return None if item is None else self.api.image_url(item, art_type)

    @override
    async def _list_art(
        self, server_item_id: str, art_type: ArtType
    ) -> list[ArtCandidate]:
        images = await self.api.pages(
            f"/Items/{server_item_id}/RemoteImages",
            REMOTE_IMAGES,
            identity=None,
            key="Images",
            params=self.api.query_params(
                type=IMAGE_TYPES[art_type], includeAllLanguages="true"
            ),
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

    @override
    async def _list_themes(self, server_item_id: str) -> list[ServerTheme]:
        listed = media_browser_items(
            await self.api.get(
                f"/Items/{server_item_id}/ThemeSongs",
                params=self.api.query_params(
                    inheritFromParent="false", **self._THEME_FIELDS
                ),
            )
        )
        themes: list[ServerTheme] = []
        for theme in listed:
            ticks = theme.get("RunTimeTicks")
            if ticks is None:
                ticks = (await self.api.item(theme["Id"])).get("RunTimeTicks")
            themes.append(
                ServerTheme(
                    id=theme["Id"],
                    path=theme.get("Path"),
                    duration=ticks / 10_000_000 if ticks is not None else None,
                )
            )
        return themes

    @override
    async def delete_theme(self, server_item_id: str, theme_id: str | None) -> None:
        """Delete a theme song; MediaBrowser themes are items of their own."""
        if theme_id:
            await self.api.delete_item(theme_id)

    @override
    async def delete_art(self, server_id: str, art_type: ArtType) -> None:
        """Delete the item's first image of the type; a saved file goes with it."""
        await self.api.request(
            "DELETE",
            f"/Items/{server_id}/Images/{IMAGE_TYPES[art_type]}",
            answered={404},
        )
