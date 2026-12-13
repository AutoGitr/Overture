"""Jellyfin media-server adapter and the MediaBrowser behaviour Emby shares."""

lazy from collections.abc import AsyncIterator, Collection, Iterable
lazy from dataclasses import replace
lazy from datetime import datetime
lazy from typing import ClassVar, override

lazy from overture.config import MediaServerConfig, Settings
lazy from overture.domain import (
    ArtType,
    CollectionOrder,
    ImageSize,
    MediaType,
    ServerAsset,
    ServerType,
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
    server_path,
    video_resolution,
)
lazy from overture.media_servers.base import BaseMediaServerProvider
lazy from overture.media_servers.collections import (
    FolderThemes,
    NoCollectionThemes,
    ServerCollections,
)
lazy from overture.media_servers.errors import MediaServerError
lazy from overture.media_servers.health import MediaServerHealthTracker
lazy from overture.media_servers.jellyfin.client import (
    COLLECTION_TYPES,
    IMAGE_TYPES,
    ITEM_TYPES,
    JellyfinClient,
    mediabrowser_stream_metadata,
    provider_ids,
)
lazy from overture.media_servers.wire import MediaBrowserItem, MediaBrowserPerson
lazy from overture.utils.time import parse_calendar_date, parse_utc_datetime

#: The media type each supported library collection type holds.
_COLLECTION_MEDIA_TYPES = frozendict(
    {collection: media_type for media_type, collection in COLLECTION_TYPES.items()}
)


def _people(people: list[MediaBrowserPerson], role: str) -> tuple[str, ...]:
    """The names of the people credited in *role*."""
    return tuple(
        name
        for person in people
        if person.get("Type") == role and (name := person.get("Name"))
    )


def _media_browser_image_url(
    client: JellyfinClient,
    item_id: str,
    kind: str,
    tag: str | None,
) -> str | None:
    """Return an image URL for a MediaBrowser item, when one exists."""
    if not tag:
        return None
    return client.api_url(f"/Items/{item_id}/Images/{kind}", tag=tag)


def _media_browser_people(
    people: list[MediaBrowserPerson], person_type: str
) -> tuple[str, ...]:
    """Return everyone credited with a MediaBrowser person type, in credit order."""
    return tuple(
        name
        for person in people
        if person.get("Type") == person_type and (name := person.get("Name"))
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
            max(listed, key=lambda season: season.file_count),
            file_count=sum(season.file_count for season in listed),
        )
        for listed in by_number.values()
    ]


class MediaBrowserProvider[C: JellyfinClient](BaseMediaServerProvider[C]):
    """Adapt MediaBrowser (Jellyfin and Emby) responses to the shared contract."""

    keeps_collections: ClassVar[bool] = True
    collections_span_libraries: ClassVar[bool] = True

    def _server_season(
        self, season: MediaBrowserItem, season_num: int, file_count: int
    ) -> ServerSeason:
        """Normalize one numbered season row with its counted episodes."""
        season_id = season["Id"]
        return ServerSeason(
            num=season_num,
            title=season.get("Name") or None,
            file_count=file_count,
            server_item_id=season_id,
            poster_url=_media_browser_image_url(
                self.client,
                season_id,
                "Primary",
                (season.get("ImageTags") or {}).get("Primary", ""),
            ),
        )

    async def _show_details(
        self, parent_id: str
    ) -> tuple[
        dict[str, list[ServerSeason]], dict[str, set[str]], dict[str, StreamMetadata]
    ]:
        """Read the seasons, resolutions and stream metadata under a library or show."""
        rows: dict[str, list[MediaBrowserItem]] = {}
        seen: set[str] = set()
        async for page in self.client.iter_seasons(parent_id):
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
            return {}, {}, {}
        episodes = await self.client.tally_episodes(parent_id)
        # A season the server could not number, such as "Season Unknown" for
        # episodes it could not place, has no number to key it by: 0 is Specials.
        return (
            {
                show_id: _one_per_number(
                    self._server_season(
                        season, season_num, episodes.per_season[season["Id"]]
                    )
                    for season in show_seasons
                    if (season_num := season.get("IndexNumber")) is not None
                )
                for show_id, show_seasons in rows.items()
            },
            episodes.resolutions,
            episodes.stream_metadata,
        )

    def _to_server_item(
        self,
        metadata: MediaBrowserItem,
        *,
        media_type: MediaType,
        library_id: str,
    ) -> ServerItem:
        """Normalize one item, without its seasons, into a ServerItem."""
        item_id = metadata["Id"]
        studios = metadata.get("Studios") or []
        people = metadata.get("People") or []
        etag = metadata.get("Etag")
        movie = media_type is MediaType.MOVIE
        if movie and not etag:
            raise MediaServerError("Media server returned a movie without an Etag")
        community_rating = metadata.get("CommunityRating")
        critic_rating = metadata.get("CriticRating")
        runtime_ticks = metadata.get("RunTimeTicks")
        server_item = ServerItem(
            id=item_id,
            title=metadata.get("Name") or "",
            sort_title=metadata.get("SortName") or None,
            year=metadata.get("ProductionYear"),
            media_type=media_type,
            guids=provider_ids(metadata),
            poster_url=_media_browser_image_url(
                self.client,
                item_id,
                "Primary",
                (metadata.get("ImageTags") or {}).get("Primary", ""),
            ),
            background_url=_media_browser_image_url(
                self.client,
                item_id,
                "Backdrop",
                next(iter(metadata.get("BackdropImageTags") or []), None),
            ),
            library_id=library_id,
            folder_path=_media_browser_item_folder(metadata, media_type),
            director_etag=etag if movie else None,
            studio=studios[0].get("Name") if studios else None,
            genres=tuple(metadata.get("Genres") or []),
            actors=_people(people, "Actor"),
            writers=_people(people, "Writer"),
            producers=_people(people, "Producer"),
            countries=tuple(metadata.get("ProductionLocations") or []),
            labels=tuple(metadata.get("Tags") or ())
            or tuple(
                name
                for tag in metadata.get("TagItems") or ()
                if (name := tag.get("Name"))
            ),
            content_rating=metadata.get("OfficialRating") or None,
            # A show's episodes are read with its seasons.
            resolutions=(resolution,)
            if movie and (resolution := video_resolution(metadata.get("Width")))
            else (),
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
        if movie:
            mediabrowser_stream_metadata(metadata).apply_to(server_item, movie=True)
        return server_item

    @override
    async def _list_sections(self) -> list[ServerSection]:
        """Return the server's movie and show libraries."""
        return [
            ServerSection(
                key=section["ItemId"],
                title=section.get("Name") or section["ItemId"],
                media_type=media_type,
            )
            for section in await self.client.get_sections()
            if (
                media_type := _COLLECTION_MEDIA_TYPES.get(
                    section.get("CollectionType") or ""
                )
            )
        ]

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
            seasons, resolutions, stream_metadata = (
                await self._show_details(section.key)
                if show and since is None
                else ({}, {}, {})
            )
            async for page in self.client.iter_section_items(
                section.key, ITEM_TYPES[section.media_type]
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
                            (
                                seasons,
                                resolutions,
                                stream_metadata,
                            ) = await self._show_details(item.id)
                        item.seasons = seasons.pop(item.id, [])
                        item.resolutions = tuple(sorted(resolutions.pop(item.id, ())))
                        if (meta := stream_metadata.pop(item.id, None)) is not None:
                            meta.apply_to(item, movie=False)
                if batch:
                    yield batch

    @override
    async def get_directors(
        self, server_item_ids: list[str]
    ) -> dict[str, tuple[str, ...]]:
        """Return every credited director of each listed movie."""
        return {
            item["Id"]: _media_browser_people(item.get("People") or [], "Director")
            for item in await self.client.get_people(server_item_ids)
        }

    @override
    async def refresh_item(
        self, item_id: str, *, unlock: Collection[ServerAsset]
    ) -> None:
        """Refresh an item, so a replaced background is the one it shows.

        MediaBrowser servers lock no fields a refresh replaces.
        """
        if ServerAsset.BACKGROUND in unlock:
            await self.client.drop_downloaded_backdrops(item_id)
        await self.client.refresh_item(item_id)

    @override
    async def web_links(self) -> ServerWebLinks:
        """Return Jellyfin web links, which open items and collections alike."""
        link = f"{self.client.web_base_url}/web/index.html#!/details?id={{id}}"
        return ServerWebLinks(item=link, collection=link)

    @override
    async def build_provider_art_request(
        self, server_item_id: str, art_type: ArtType, size: ImageSize | None
    ) -> ProviderImageRequest:
        """Return an image request, scaled by the server when sized."""
        params = (
            {}
            if size is None
            else {"maxWidth": str(art_type.display_width), "quality": "90"}
        )
        return ProviderImageRequest(
            url=self.client.api_url(
                f"/Items/{server_item_id}/Images/{IMAGE_TYPES[art_type]}", **params
            ),
            headers=self.client.auth_headers,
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
        """Request a BoxSet's image as any item's: by its ID, not its address."""
        return await self.build_provider_art_request(server_item_id, art_type, size)

    @override
    async def get_active_art_url(self, server_id: str, art_type: ArtType) -> str | None:
        """Return the currently selected artwork URL."""
        return await self.client.get_active_image_url(server_id, art_type)

    @override
    async def get_collection_image_url(
        self, server_collection_id: str, art_type: ArtType
    ) -> str | None:
        """Return the BoxSet's image URL with its tag, which changes on upload."""
        boxset = await self.client.get_item(server_collection_id)
        tag = (
            next(iter(boxset.get("BackdropImageTags") or []), None)
            if art_type is ArtType.BACKGROUND
            else (boxset.get("ImageTags") or {}).get(IMAGE_TYPES[art_type])
        )
        return _media_browser_image_url(
            self.client, server_collection_id, IMAGE_TYPES[art_type], tag
        )

    @override
    async def delete_theme(self, server_item_id: str, theme_id: str | None) -> None:
        """Delete a theme song; MediaBrowser themes are items of their own."""
        if theme_id:
            await self.client.delete_item(theme_id)

    @override
    async def delete_art(self, server_id: str, art_type: ArtType) -> None:
        await self.client.delete_image(server_id, art_type)


class MediaBrowserCollections(ServerCollections):
    """MediaBrowser's BoxSets, which it keeps outside its libraries."""

    def __init__(
        self,
        client: JellyfinClient,
        *,
        themes: FolderThemes | NoCollectionThemes,
    ) -> None:
        super().__init__(themes=themes)
        self._client = client

    @override
    async def list_all(self) -> list[ServerCollection]:
        """Return every BoxSet; Jellyfin keeps them outside the libraries."""
        return [
            await self._server_collection(boxset)
            for boxset in await self._client.get_boxsets()
        ]

    @override
    async def find(
        self, library_id: str, title: str, media_type: MediaType
    ) -> ServerCollection | None:
        """BoxSets are outside the libraries, so any of the title is the one."""
        wanted = title.casefold()
        boxset = next(
            (
                boxset
                for boxset in await self._client.get_boxsets()
                if (boxset.get("Name") or "").casefold() == wanted
            ),
            None,
        )
        return None if boxset is None else await self._server_collection(boxset)

    async def _server_collection(self, boxset: MediaBrowserItem) -> ServerCollection:
        boxset_id = boxset["Id"]
        tmdb_id = provider_ids(boxset).get("tmdb", "")
        return ServerCollection(
            id=boxset_id,
            title=boxset.get("Name") or "",
            member_ids=tuple(await self._client.get_boxset_member_ids(boxset_id)),
            summary=boxset.get("Overview") or None,
            thumb_url=_media_browser_image_url(
                self._client,
                boxset_id,
                "Primary",
                (boxset.get("ImageTags") or {}).get("Primary"),
            ),
            art_url=_media_browser_image_url(
                self._client,
                boxset_id,
                "Backdrop",
                next(iter(boxset.get("BackdropImageTags") or []), None),
            ),
            tmdb_id=int(tmdb_id) if tmdb_id.isdecimal() else None,
            path=boxset.get("Path"),
            added_at=parse_utc_datetime(boxset.get("DateCreated")),
        )

    @override
    async def create(
        self, library_id: str, title: str, media_type: MediaType, member_ids: list[str]
    ) -> ServerCollection:
        collection_id, held = await self._client.create_collection(title, member_ids)
        metadata = await self._client.get_item(collection_id)
        return ServerCollection(
            id=collection_id,
            title=title,
            member_ids=tuple(held),
            library_id=library_id,
            media_type=media_type,
            path=metadata.get("Path"),
        )

    @override
    async def delete(self, server_collection_id: str) -> None:
        await self._client.delete_item(server_collection_id)

    @override
    async def exists(self, server_collection_id: str) -> bool:
        return await self._client.has_item(server_collection_id)

    @override
    async def update_details(
        self,
        server_collection_id: str,
        library_id: str,
        details: CollectionDetails,
    ) -> None:
        await self._client.update_collection_details(server_collection_id, details)

    @override
    async def member_ids(self, server_collection_id: str) -> list[str]:
        return await self._client.get_boxset_member_ids(server_collection_id)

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
            server_collection_id, server_item_ids, append=append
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


class JellyfinProvider(MediaBrowserProvider[JellyfinClient]):
    """Adapt Jellyfin responses to the shared media-server contract."""

    server_type: ClassVar[ServerType] = ServerType.JELLYFIN

    def __init__(
        self,
        *,
        client: JellyfinClient | None = None,
        server: MediaServerConfig,
        server_id: int,
        app_config: Settings,
        health: MediaServerHealthTracker | None = None,
    ) -> None:
        super().__init__(
            client=client or JellyfinClient(server=server, health=health),
            server_id=server_id,
            app_config=app_config,
        )
        self.collections = MediaBrowserCollections(self.client, themes=FolderThemes())
