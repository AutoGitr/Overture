"""Plex API client."""

lazy import asyncio
lazy import bisect
lazy import logging
lazy import urllib.parse
lazy from collections.abc import AsyncIterator, Callable, Collection, Mapping, Sequence
lazy from http import HTTPStatus
lazy from ipaddress import IPv4Address
lazy from typing import Any, ClassVar, Literal, Unpack, override

lazy import httpx2

lazy from overture.collection_rules.fields import PLEX_COLLECTION_KEY
lazy from overture.config import MediaServerConfig, Settings
lazy from overture.domain import (
    ArtType,
    CollectionFiltering,
    CollectionMode,
    CollectionOrder,
    MediaType,
)
lazy from overture.integrations.http import (
    ClientFactory,
    LazyClient,
    QueryParams,
    RequestOptions,
    create_client,
)
lazy from overture.media_servers.adapters import (
    CollectionDetails,
    ItemIdentity,
    MemberChange,
    MemberWrite,
    ServerTheme,
    StreamMetadata,
    audio_layout_label,
    stream_codec_label,
    stream_language_label,
)
lazy from overture.media_servers.errors import (
    MediaServerError,
    MediaServerUnavailableError,
)
lazy from overture.media_servers.health import MediaServerHealthTracker
lazy from overture.media_servers.http_client import MediaServerHttpClient
lazy from overture.media_servers.wire import (
    PlexMetadata,
    PlexResource,
    PlexSection,
    plex_artwork_page,
    plex_items,
    plex_machine_identifier,
    plex_page,
    plex_resources,
    plex_sections_page,
    wire_object,
)
lazy from overture.schemas.art import ArtCandidate
lazy from overture.utils.art_urls import (
    art_preview_url,
    art_source_label,
    public_art_url,
)
lazy from overture.utils.image_fetch import RemoteImageError, sniff_image_size
lazy from overture.utils.ssrf import LOOPBACK_HOSTS
lazy from overture.version import APP_VERSION

logger = logging.getLogger(__name__)

#: How Overture introduces itself to Plex and plex.tv.
_CLIENT_HEADERS = frozendict(
    {
        "X-Plex-Client-Identifier": "overture-server",
        "X-Plex-Product": "Overture",
        "X-Plex-Version": APP_VERSION,
        "Accept": "application/json",
    }
)
#: The port Plex listens on unless it is told otherwise.
_PLEX_PORT = 32400
#: How long a host may stay silent while a candidate is measured: a listing
#: waits for every one, and shows an image without its size too.
_SIZE_TIMEOUT_SECONDS = 5.0
#: The artwork listing that offers each art type's alternatives.
_ARTWORK_LISTING = frozendict(
    {
        ArtType.POSTER: "posters",
        ArtType.SEASON_POSTER: "posters",
        ArtType.BACKGROUND: "arts",
    }
)

#: Plex's metadata type number of each media type.
_PLEX_TYPES = frozendict({MediaType.MOVIE: 1, MediaType.SHOW: 2})
#: Plex's metadata type number for episodes, whose fields show sections test.
_EPISODE_TYPE = 4
#: Plex's metadata type number for collections.
_COLLECTION_TYPE = 18
#: What a listing read for its keys leaves out: by default Plex reads each row's
#: media, tags and summary too.
_KEYS_ONLY = frozendict(
    {
        "excludeElements": (
            "Media,Genre,Country,Guid,Rating,Collection,Director,Writer,Role,"
            "Producer,Similar,Style,Mood,Format"
        ),
        "excludeFields": "summary,tagline",
    }
)
#: Seconds to wait for Plex to optimize its database, which rewrites all of it.
_OPTIMIZE_TIMEOUT = 600
#: The member orders Plex keeps itself; others are stored as a custom order.
PLEX_COLLECTION_SORTS: frozendict[CollectionOrder, int] = frozendict(
    {
        CollectionOrder.RELEASE_ASC: 0,
        CollectionOrder.TITLE_ASC: 1,
    }
)
PLEX_CUSTOM_SORT = 2
#: The collection preferences Plex stores as numbers, as plexapi names them.
PLEX_COLLECTION_MODES: frozendict[CollectionMode, int] = frozendict(
    {
        CollectionMode.DEFAULT: -1,
        CollectionMode.HIDE: 0,
        CollectionMode.HIDE_ITEMS: 1,
        CollectionMode.SHOW_ITEMS: 2,
    }
)
PLEX_COLLECTION_FILTERING: frozendict[CollectionFiltering, int] = frozendict(
    {
        CollectionFiltering.ADMIN: 0,
        CollectionFiltering.USER: 1,
    }
)


def _codec_name(title: str, _key: str) -> str | None:
    return stream_codec_label(title)


def _layout_name(title: str, _key: str) -> str | None:
    return audio_layout_label(title)


#: The stream fields, whose values Plex names its own way (``dca``, ``Deutsch``),
#: with the stream metadata each fills and how Overture names a value of it.
_STREAM_FIELDS: frozendict[str, tuple[str, Callable[[str, str], str | None]]] = (
    frozendict(
        {
            "audioLanguage": ("audio_languages", stream_language_label),
            "subtitleLanguage": ("subtitle_languages", stream_language_label),
            "videoCodec": ("video_codecs", _codec_name),
            "audioCodec": ("audio_codecs", _codec_name),
            "subtitleCodec": ("subtitle_codecs", _codec_name),
            "audioLayout": ("audio_layouts", _layout_name),
        }
    )
)
#: Episode boolean filter keys: (query_key, attr).
_SHOW_FLAG_FILTERS: tuple[tuple[str, str], ...] = (
    ("episode.hdr", "hdr"),
    ("episode.dovi", "dolby_vision"),
    ("episode.hdr10plus", "hdr10_plus"),
    ("episode.atmos", "atmos"),
)


#: Where an item's metadata lists a filter field's values, when not under the
#: field's capitalised name.
_TAG_LISTS = {"actor": "Role"}


def plex_value_name(field: str, key: str, title: str) -> str | None:
    """Name a value Plex lists for a filter field as synced items hold it.

    ``None`` is a stream value items never hold, such as an unknown language.
    """
    stream = _STREAM_FIELDS.get(field.removeprefix("episode."))
    return stream[1](title, key) if stream else title


def _filter_key(key: str) -> str:
    """Decode a filter value's key; Plex percent-encodes some once or twice.

    Studios arrive as ``A%2520B`` and ratings as ``16%2B``, and Plex matches
    only the decoded value.
    """
    while (decoded := urllib.parse.unquote(key)) != key:
        key = decoded
    return key


def plex_web_link(
    kind: Literal["metadata", "collections"],
    machine_id: str | None,
    *,
    server: MediaServerConfig,
) -> str:
    """Return the Plex web link of an item or collection, ``{id}`` for its key."""
    key = urllib.parse.quote(f"/library/{kind}/", safe="") + "{id}"
    if machine_id:
        return f"https://app.plex.tv/desktop/#!/server/{machine_id}/details?key={key}"
    return f"{server.url}/web/index.html#!/server/details?key={key}"


def _owned_servers(resources: list[PlexResource]) -> list[PlexResource]:
    """Return the media servers the account owns among its plex.tv resources.

    The token is the owner's, so it must never reach a server shared with the
    account, whose LAN address can also collide with the owner's.
    """
    return [
        resource
        for resource in resources
        if "server"
        in {item.strip() for item in resource.get("provides", "").split(",")}
        and resource.get("owned")
        and resource.get("clientIdentifier")
    ]


def _server_at(servers: list[PlexResource], url: str) -> str | None:
    """Return the server listed at *url*'s address, or the only one there is."""
    parsed = urllib.parse.urlsplit(url)
    host = (parsed.hostname or "").lower()
    port = parsed.port or _PLEX_PORT
    matches = {
        server.get("clientIdentifier")
        for server in servers
        for connection in server.get("connections") or []
        if connection.get("address", "").lower() == host
        and connection.get("port") == port
    }
    if len(matches) == 1:
        return matches.pop()
    if not matches and len(servers) == 1:
        return servers[0].get("clientIdentifier")
    return None


def _secure_candidates(resource: PlexResource, server: MediaServerConfig) -> list[str]:
    """Return the server's plex.direct origins in the order to prefer them.

    The configured IPv4 address comes first under the server's certificate
    domain, since plex.tv lists the addresses Plex sees, not the one a
    container network or port mapping exposes. Local addresses follow before
    remote ones, so LAN traffic stays off the WAN.
    """
    connections = sorted(
        resource.get("connections") or [],
        key=lambda connection: not connection.get("local", False),
    )
    origins = [
        origin
        for connection in connections
        if (origin := server.plex_direct_origin(connection.get("uri", "")))
    ]
    if origins:
        # plex.direct names are <address>.<server hash>.plex.direct.
        domain = (urllib.parse.urlsplit(origins[0]).hostname or "").split(".", 1)[1]
        origins.insert(
            0, server.plex_direct_origin(_address_origin(server.url, domain))
        )
    return list(dict.fromkeys(origin for origin in origins if origin))


def _address_origin(url: str, domain: str) -> str:
    """Return the HTTPS origin naming *url*'s IPv4 address in *domain*, or ``""``."""
    parsed = urllib.parse.urlsplit(url)
    try:
        address = IPv4Address(parsed.hostname or "")
    except ValueError:
        return ""
    return (
        f"https://{str(address).replace('.', '-')}.{domain}:{parsed.port or _PLEX_PORT}"
    )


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


class PlexClient(MediaServerHttpClient):
    """Interface to the Plex Media Server API."""

    _PAGE_PARAMETERS: ClassVar[tuple[str, str]] = (
        "X-Plex-Container-Start",
        "X-Plex-Container-Size",
    )

    def __init__(
        self,
        *,
        server: MediaServerConfig,
        app_config: Settings,
        client_factory: ClientFactory = create_client,
        health: MediaServerHealthTracker | None = None,
    ) -> None:
        """Initialize instance state."""
        super().__init__(server=server, client_factory=client_factory, health=health)
        self._app_config = app_config
        self._machine_identifier: str | None = None

        async def build_public() -> httpx2.AsyncClient:
            return client_factory()

        #: Credential-free client shared by public image probes.
        self._public_images = LazyClient(build_public, name="Plex public image")

    @property
    @override
    def auth_headers(self) -> dict[str, str]:
        """Authenticate with the configured Plex token."""
        return {"X-Plex-Token": self.server.api_key.get_secret_value()}

    @override
    async def close(self) -> None:
        """Close both the media-server API client and public image client."""
        await super().close()
        await self._public_images.close()

    async def get_machine_identifier(self) -> str | None:
        """Get the Plex server machine identifier."""
        if self._machine_identifier:
            return self._machine_identifier
        try:
            self._machine_identifier = plex_machine_identifier(
                await self._get("/identity")
            )
        except MediaServerError as e:
            logger.warning("Could not read the Plex machine identifier: %s", e)
            return None
        return self._machine_identifier

    async def resolve_secure_url(self) -> str | None:
        """Return a verified plex.direct origin, or ``None`` to keep the configured URL.

        Plex's certificate names only plex.direct hosts, and "Required" secure
        connections refuse plain HTTP, so a configured URL that is not already
        verified HTTPS is upgraded to an address plex.tv lists for the server.
        Raises when the server answers at neither.
        """
        configured = self.server.url
        parsed = urllib.parse.urlsplit(configured)
        verify = self.server.verify_tls_for()
        identity = await self._identify(configured, verify=verify)
        if identity and (
            (parsed.scheme == "https" and verify) or parsed.hostname in LOOPBACK_HOSTS
        ):
            self._machine_identifier = identity
            return None

        servers = await self._account_servers()
        machine_id = identity or _server_at(servers, configured)
        server = next(
            (s for s in servers if s.get("clientIdentifier") == machine_id), None
        )
        if machine_id and server:
            self._machine_identifier = machine_id
            candidates = _secure_candidates(server, self.server)
            # Probe every address at once but take the most preferred one that
            # proves the server's identity under a verified certificate.
            probes = [
                asyncio.create_task(self._identify(candidate, verify=True))
                for candidate in candidates
            ]
            try:
                for candidate, probe in zip(candidates, probes, strict=True):
                    if await probe == machine_id:
                        logger.info(
                            "Connected to %s securely through plex.direct",
                            self.server.title,
                        )
                        return self.server.trust_plex_secure_url(candidate)
            finally:
                for probe in probes:
                    probe.cancel()
                await asyncio.gather(*probes, return_exceptions=True)
            if candidates:
                logger.warning(
                    "No plex.direct address of the Plex server answered; check "
                    "that DNS rebinding protection allows plex.direct"
                )

        if identity:
            self._machine_identifier = identity
            return None
        raise MediaServerUnavailableError("Media server is unavailable")

    async def _identify(self, origin: str, *, verify: bool) -> str | None:
        """Return the machine identifier the server at *origin* reports."""
        try:
            async with self._client_factory(
                base_url=origin, verify=verify, headers=dict(_CLIENT_HEADERS)
            ) as client:
                response = await client.get("/identity")
                response.raise_for_status()
                return plex_machine_identifier(response.json())
        except (httpx2.HTTPError, MediaServerError, ValueError) as exc:
            logger.debug("Plex did not identify itself: %s", exc)
            return None

    async def _account_servers(self) -> list[PlexResource]:
        """Return the media servers the token's account owns, or none."""
        try:
            async with self._client_factory(
                headers={**_CLIENT_HEADERS, **self.auth_headers}
            ) as client:
                response = await client.get(
                    "https://plex.tv/api/v2/resources", params={"includeHttps": 1}
                )
                response.raise_for_status()
                return _owned_servers(plex_resources(response.json()))
        except (httpx2.HTTPError, MediaServerError, ValueError) as exc:
            logger.warning("Could not list the Plex servers on plex.tv: %s", exc)
            return []

    async def base_url(self) -> str:
        """Return the origin Plex is reached at, secure when plex.tv offers one."""
        return str((await self.get_client()).base_url).rstrip("/")

    @override
    async def _create_client(self) -> httpx2.AsyncClient:
        """Build an authenticated Plex client, preferring a secure origin."""
        base_url = await self.resolve_secure_url() or self.server.url
        return self._client_factory(
            base_url=base_url,
            verify=self.server.verify_tls_for(base_url),
            headers={**_CLIENT_HEADERS, **self.auth_headers},
        )

    @override
    async def _get(self, path: str, **options: Unpack[RequestOptions]) -> Any:
        response = await self._request("GET", path, **options)
        data = wire_object(self._json(response))
        container = wire_object(data.get("MediaContainer"))
        data["MediaContainer"] = container
        for field, header in (
            ("totalSize", "X-Plex-Container-Total-Size"),
            ("offset", "X-Plex-Container-Start"),
        ):
            if header in response.headers:
                try:
                    value = int(response.headers[header])
                except ValueError as exc:
                    raise MediaServerError(
                        "Plex returned invalid pagination headers"
                    ) from exc
                if field in container and container[field] != value:
                    raise MediaServerError(
                        "Plex returned conflicting pagination metadata"
                    )
                container[field] = value
        return data

    async def get_sections(self) -> list[PlexSection]:
        """Return the server's library sections."""
        return await self._pages(
            "/library/sections/all",
            params=None,
            parse=plex_sections_page,
            identity=lambda section: str(section["key"]),
        )

    async def _metadata(
        self, path: str, params: QueryParams | None = None
    ) -> list[PlexMetadata]:
        return await self._pages(
            path,
            params=params,
            parse=plex_page,
            identity=lambda item: str(item["ratingKey"]),
        )

    async def iter_section_items(
        self, section_key: str
    ) -> AsyncIterator[list[PlexMetadata]]:
        """Yield validated media pages without retaining the whole section.

        Plex builds each response on one thread, so four pages in flight
        listed 3,758 movies in 0.9 s against 1.5 s one page at a time.
        """
        async for page in self._page_batches(
            f"/library/sections/{section_key}/all",
            params={"includeGuids": 1},
            parse=plex_page,
            identity=lambda item: str(item["ratingKey"]),
            track_all_ids=False,
            require_total=True,
            prefetch=4,
        ):
            yield page

    async def get_full_metadata(
        self, rating_keys: list[str], *, children: bool
    ) -> list[PlexMetadata]:
        """Return the full metadata of up to a page of items in one request.

        Section listings shorten tag lists (genres, countries, cast) and leave
        out producers, labels and show folders; the metadata carries them all
        with the item's GUIDs, and with *children* a show's season rows too.
        """
        return plex_items(
            await self._get(
                f"/library/metadata/{','.join(rating_keys)}",
                params={"includeChildren": 1} if children else None,
            )
        )

    async def _matching_keys(
        self, section_key: str, item_type: int, **filters: str | int
    ) -> list[PlexMetadata]:
        """The section's items of a type that pass *filters*, read for their keys."""
        data = await self._get(
            f"/library/sections/{section_key}/all",
            params={"type": item_type, **filters, **_KEYS_ONLY},
        )
        return plex_items(data)

    async def get_in_progress_shows(self, section_key: str) -> set[str]:
        """Return the shows of a section with an episode partly played."""
        return {
            str(key)
            for row in await self._matching_keys(
                section_key, _EPISODE_TYPE, inProgress=1
            )
            if (key := row.get("grandparentRatingKey")) is not None
        }

    async def get_show_resolutions(self, section_key: str) -> dict[str, set[str]]:
        """Return the resolutions of each show's episodes in a section, by show.

        A show section filters its shows by their episodes' resolution, so one
        listing per resolution its episodes hold covers every show.
        """
        held: dict[str, set[str]] = {}
        for resolution, _ in await self.get_filter_choices(
            section_key, MediaType.SHOW, "episode.resolution"
        ):
            for row in await self._matching_keys(
                section_key,
                _PLEX_TYPES[MediaType.SHOW],
                **{"episode.resolution": resolution},
            ):
                held.setdefault(str(row["ratingKey"]), set()).add(resolution)
        return held

    async def get_show_stream_metadata(
        self, section_key: str
    ) -> dict[str, StreamMetadata]:
        """Return episode stream metadata aggregated per show in *section_key*."""
        held: dict[str, StreamMetadata] = {}
        for field, (attr, _) in _STREAM_FIELDS.items():
            filter_key = f"episode.{field}"
            for key, name in await self.get_filter_choices(
                section_key, MediaType.SHOW, filter_key
            ):
                for row in await self._matching_keys(
                    section_key, _PLEX_TYPES[MediaType.SHOW], **{filter_key: key}
                ):
                    meta = held.setdefault(
                        str(row["ratingKey"]), StreamMetadata(seen_media=True)
                    )
                    getattr(meta, attr).add(name)
        for filter_key, attr in _SHOW_FLAG_FILTERS:
            for row in await self._matching_keys(
                section_key, _PLEX_TYPES[MediaType.SHOW], **{filter_key: "1"}
            ):
                meta = held.setdefault(
                    str(row["ratingKey"]), StreamMetadata(seen_media=True)
                )
                setattr(meta, attr, True)
        for meta in held.values():
            if meta.dolby_vision or meta.hdr10_plus:
                meta.hdr = True
        return held

    async def get_metadata(
        self, rating_key: str, *, include_fields: str | None = None
    ) -> PlexMetadata | None:
        """Return the item's metadata, with *include_fields* added, or None."""
        params = {"includeFields": include_fields} if include_fields else None
        items = plex_items(
            await self._get(f"/library/metadata/{rating_key}", params=params)
        )
        return items[0] if items else None

    async def get_children(self, rating_key: str) -> list[PlexMetadata]:
        """Return the item's children, read for their keys and numbers."""
        return await self._metadata(
            f"/library/metadata/{rating_key}/children", {**_KEYS_ONLY}
        )

    async def get_art_url(
        self, rating_key: str, field: Literal["thumb", "art"]
    ) -> str | None:
        """Return the URL of the poster (thumb) or background (art) Plex shows."""
        metadata = await self.get_metadata(rating_key, include_fields=field)
        url = metadata.get(field) if metadata else None
        return await self.asset_url(url) if url else None

    async def _theme_id(self, rating_key: str) -> str | None:
        """Return the version of the item's theme, or ``None`` without one."""
        metadata = await self.get_metadata(rating_key, include_fields="theme")
        theme = metadata.get("theme") if metadata else None
        return str(theme) if theme else None

    async def asset_url(self, path: str) -> str:
        """Return the absolute URL of a Plex asset path."""
        if path.startswith("/") and not path.startswith("//"):
            client = await self.get_client()
            return f"{str(client.base_url).rstrip('/')}{path}"
        parsed = urllib.parse.urlsplit(path)
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or parsed.username
        ):
            raise MediaServerError("Plex returned an invalid asset URL")
        return path

    @override
    async def find_item_id(self, item: ItemIdentity) -> str | None:
        """Find a Plex ratingKey by matching GUIDs, memoized per item identity."""
        return await self._cache.get_or_compute(
            ("find_item", item.media_type, item.tmdb_id, item.tvdb_id, item.imdb_id),
            self._find_item_id,
            item,
        )

    async def _find_item_id(self, item: ItemIdentity) -> str | None:
        wanted = {
            f"{source}://{value}"
            for source, value in (
                ("tmdb", item.tmdb_id),
                ("tvdb", item.tvdb_id),
                ("imdb", item.imdb_id),
            )
            if value is not None
        }
        for section in await self.get_sections():
            if section["type"] != item.media_type:
                continue
            items = await self._metadata(
                f"/library/sections/{section['key']}/all",
                {"title": item.title, "includeGuids": 1},
            )
            for metadata in items:
                if wanted.intersection(
                    guid.get("id", "") for guid in metadata.get("Guid") or []
                ):
                    return str(metadata["ratingKey"])
        return None

    @override
    async def find_season_id(self, show_id: str, season_num: int) -> str | None:
        for season in await self.get_children(show_id):
            if season.get("index") == season_num:
                return str(season["ratingKey"])
        return None

    @override
    async def get_art_candidates(
        self, item_id: str, art_type: ArtType
    ) -> list[ArtCandidate]:
        """Get alternate art candidates from Plex, cached by item."""
        return await self._cache.get_or_compute(
            ("art", item_id, art_type),
            self._get_art_candidates,
            item_id,
            art_type,
        )

    async def _get_art_candidates(
        self, rating_key: str, art_type: ArtType
    ) -> list[ArtCandidate]:
        raw_items = await self._pages(
            f"/library/metadata/{rating_key}/{_ARTWORK_LISTING[art_type]}",
            params={"includeFields": "key,thumb,width,height"},
            parse=plex_artwork_page,
            identity=None,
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
        sniffer = await self._public_images.get()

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

    async def unlock_fields(self, rating_key: str, fields: Collection[str]) -> None:
        """Unlock *fields* (``thumb``, ``art``, ``theme``) for a refresh to replace."""
        if fields:
            await self._request(
                "PUT",
                f"/library/metadata/{rating_key}",
                params={f"{field}.locked": "0" for field in sorted(fields)},
            )

    async def refresh_item(self, rating_key: str, *, unlock: Collection[str]) -> None:
        """Refresh an item so it adopts its local files for the *unlock* fields.

        Plex picks up an item's local artwork and theme on refresh only once
        its poster listing has been read, as its metadata editor does; without
        that read, the refresh leaves a missing or uploaded asset in place.
        Reading the theme or background listing instead does not help.
        """
        await self._request(
            "GET", f"/library/metadata/{rating_key}/posters", answered={404}
        )
        await self.unlock_fields(rating_key, unlock)
        await self._request(
            "PUT", f"/library/metadata/{rating_key}/refresh", idempotent=True
        )

    @override
    async def get_theme_songs(self, item_id: str) -> list[ServerTheme]:
        """Return the item's theme, if any, with the URL that serves its file.

        The URL leaves out the version segment of the ``theme`` field, as the
        collection-theme check does: Plex serves the same file either way, and
        requests with the segment coincided with "Time value greater than
        duration" in its log.
        """
        theme_id = await self._theme_id(item_id)
        if not theme_id:
            return []
        url = await self.asset_url(f"/library/metadata/{item_id}/theme")
        return [ServerTheme(id=theme_id, url=url)]

    async def delete_theme(self, rating_key: str) -> None:
        """Delete the item's theme; Plex locks the field until it is unlocked."""
        await self._request("DELETE", f"/library/metadata/{rating_key}/theme")

    async def delete_art(self, rating_key: str, field: Literal["thumb", "art"]) -> None:
        """Delete the item's or collection's poster (thumb) or background (art).

        Plex locks the field it deletes; unlocked, its next refresh fills it
        with Plex's own art, as Jellyfin's and Emby's refreshes do theirs.
        """
        await self._request("DELETE", f"/library/metadata/{rating_key}/{field}")
        await self.unlock_fields(rating_key, (field,))

    async def get_collections(self, section_key: str) -> list[PlexMetadata]:
        """Return a section's collections with their theme field."""
        return await self._metadata(
            f"/library/sections/{section_key}/collections",
            {"includeGuids": 0, "includeFields": "theme"},
        )

    async def get_collection_member_ids(self, rating_key: str) -> list[str]:
        """Return the rating keys of the items a collection holds."""
        children = await self._metadata(
            f"/library/collections/{rating_key}/children", {**_KEYS_ONLY}
        )
        return [str(child["ratingKey"]) for child in children]

    async def upload_collection_theme(self, rating_key: str, mp3_bytes: bytes) -> str:
        """Upload *mp3_bytes* as the collection's theme and return its ID."""
        await self._request(
            "POST",
            f"/library/metadata/{rating_key}/themes",
            content=mp3_bytes,
            headers={"Content-Type": "audio/mpeg"},
            timeout=300,
        )
        await self.unlock_fields(rating_key, ("theme",))
        theme_id = await self._theme_id(rating_key)
        if not theme_id:
            raise MediaServerError("Plex did not return the uploaded collection theme")
        return theme_id

    async def delete_collection_theme(self, rating_key: str) -> None:
        """Delete a collection theme and unlock the field the deletion locked."""
        await self.delete_theme(rating_key)
        await self.unlock_fields(rating_key, ("theme",))

    @override
    async def test_connection(self) -> bool:
        try:
            plex_machine_identifier(await self._get("/identity"))
        except MediaServerError:
            return False
        return True

    async def _collection_uri(self, member_ids: list[str]) -> str:
        machine_id = await self.get_machine_identifier()
        if not machine_id:
            raise MediaServerError("Plex returned no server identity")
        items = f"/{','.join(member_ids)}" if member_ids else ""
        # Without items Plex makes an empty collection, as a separator is.
        return (
            f"server://{machine_id}/com.plexapp.plugins.library/library/metadata{items}"
        )

    async def _smart_collection_uri(
        self, section_key: str, media_type: MediaType, filter_query: str
    ) -> str:
        machine_id = await self.get_machine_identifier()
        if not machine_id:
            raise MediaServerError("Plex returned no server identity")
        type_num = _PLEX_TYPES[media_type]
        suffix = f"&{filter_query}" if filter_query else ""
        return (
            f"server://{machine_id}/com.plexapp.plugins.library"
            f"/library/sections/{section_key}/all?type={type_num}{suffix}"
        )

    async def create_collection(
        self, section_key: str, title: str, media_type: MediaType, member_ids: list[str]
    ) -> PlexMetadata:
        """Create a regular collection, with its initial members."""
        response = await self._request(
            "POST",
            "/library/collections",
            params={
                "sectionId": section_key,
                "title": title,
                "smart": "0",
                "type": _PLEX_TYPES[media_type],
                "uri": await self._collection_uri(member_ids),
            },
        )
        rows = plex_items(self._json(response))
        if len(rows) != 1:
            raise MediaServerError("Plex did not return the new collection")
        return rows[0]

    async def create_smart_collection(
        self,
        section_key: str,
        title: str,
        media_type: MediaType,
        filter_query: str,
    ) -> PlexMetadata:
        """Create a smart collection backed by a Plex filter query."""
        response = await self._request(
            "POST",
            "/library/collections",
            params={
                "sectionId": section_key,
                "title": title,
                "smart": "1",
                "type": _PLEX_TYPES[media_type],
                "uri": await self._smart_collection_uri(
                    section_key, media_type, filter_query
                ),
            },
        )
        rows = plex_items(self._json(response))
        if len(rows) != 1:
            raise MediaServerError("Plex did not return the new smart collection")
        return rows[0]

    async def update_smart_collection_filter(
        self,
        collection_id: str,
        section_key: str,
        media_type: MediaType,
        filter_query: str,
    ) -> None:
        """Update the filter URI of an existing smart collection."""
        await self._request(
            "PUT",
            f"/library/collections/{collection_id}/items",
            params={
                "uri": await self._smart_collection_uri(
                    section_key, media_type, filter_query
                )
            },
        )

    async def sync_item_labels(
        self,
        section_key: str,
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
        type_num = _PLEX_TYPES[media_type]
        groups: dict[tuple[str, ...], list[str]] = {}
        for item_id, existing in add.items():
            others = {tag for tag in existing if tag.casefold() != label.casefold()}
            kept = tuple(sorted({*others, label}, key=str.casefold))
            groups.setdefault(kept, []).append(item_id)
        for labels, ids in groups.items():
            await self._request(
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
            await self._request(
                "PUT",
                f"/library/sections/{section_key}/all",
                params={
                    "type": type_num,
                    "id": ",".join(remove_ids),
                    "includeExternalMedia": 1,
                    "label[].tag.tag-": label,
                },
            )

    async def get_filter_choices(
        self, section_key: str, media_type: MediaType, field: str
    ) -> list[tuple[str, str]]:
        """List the keys and names of a field's values in a section.

        Show sections list the values of an ``episode.`` field among episodes.
        Plex filters by a collection's index and keeps each under the title it
        was made with, so collections are given by their rating key, which
        names them for good. Plex cannot filter by a smart collection.

        A stream field's values are named as synced items hold them, so one
        name can stand for several keys (``5.1`` and ``5.1(side)``).
        """
        if field == PLEX_COLLECTION_KEY:
            return [
                (str(row["index"]), str(row["ratingKey"]))
                for row in map(wire_object, await self.get_collections(section_key))
                if row.get("index") is not None
                and row.get("ratingKey") is not None
                and str(row.get("smart", "0")) not in {"1", "true", "True"}
            ]
        episode_field = field.removeprefix("episode.")
        data = await self._get(
            f"/library/sections/{section_key}/{episode_field}",
            params={
                "type": _EPISODE_TYPE
                if episode_field != field
                else _PLEX_TYPES[media_type]
            },
        )
        entries: list[object] = data["MediaContainer"].get("Directory") or []
        return [
            (key, name)
            for entry in map(wire_object, entries)
            if entry.get("key") is not None
            and (key := _filter_key(str(entry["key"])))
            and (name := plex_value_name(field, key, str(entry.get("title") or key)))
        ]

    async def get_item_filter_choices(
        self, rating_key: str, field: str
    ) -> list[tuple[str, str]]:
        """List the keys and names of the values an item holds in a filter field.

        A section's list of a field's values can leave out many that its items
        hold, such as most actors, while each item names its own with the
        filter that selects them (``actor=95049``).
        """
        item = await self.get_metadata(rating_key) or {}
        entries: list[object] = (
            item.get(_TAG_LISTS.get(field, field.capitalize())) or []
        )
        return [
            (key, str(entry.get("tag") or key))
            for entry in map(wire_object, entries)
            if (key := _filter_key(str(entry.get("filter", "")).partition("=")[2]))
        ]

    async def find_matching(
        self, section_key: str, media_type: MediaType, filter_query: str, size: int
    ) -> tuple[int, list[str]]:
        """How many items a smart filter matches, and the first *size* of them."""
        suffix = f"&{filter_query}" if filter_query else ""
        # httpx replaces a path's query with ``params``, which would drop the
        # filter, so the page bounds join the query here.
        data = await self._get(
            f"/library/sections/{section_key}/all?type={_PLEX_TYPES[media_type]}"
            f"&X-Plex-Container-Start=0&X-Plex-Container-Size={size}"
            f"&{urllib.parse.urlencode(_KEYS_ONLY)}{suffix}"
        )
        page = plex_page(data)
        return (
            page.total if page.total is not None else len(page.items),
            [str(key) for row in page.items if (key := row.get("ratingKey"))],
        )

    async def order_collection_hubs(
        self, section_key: str, collection_ids: Sequence[str]
    ) -> None:
        """Put promoted collections' rows first on Plex's Home, in this order.

        Only a row out of its place moves: after the one before it, or to the
        top as the first.
        """
        wanted = [_collection_hub(section_key, held) for held in collection_ids]
        if not wanted:
            return
        path = f"/hubs/sections/{section_key}/manage"
        shown = [hub.get("identifier") for hub in await self._hubs(path)]
        for position, identifier in enumerate(wanted):
            if shown[position : position + 1] == [identifier]:
                continue
            await self._request(
                "PUT",
                f"{path}/{identifier}/move",
                params={"after": wanted[position - 1]} if position else None,
            )
            if identifier in shown:
                shown.remove(identifier)
            shown.insert(position, identifier)

    async def _hubs(self, path: str, **params: str) -> list[dict[str, Any]]:
        """The rows Plex can show on its Home from a section, in their order."""
        data = wire_object(await self._get(path, params=params))
        return wire_object(data.get("MediaContainer")).get("Hub") or []

    async def delete_collection(self, collection_id: str) -> None:
        """Delete only the collection metadata."""
        await self._request("DELETE", f"/library/metadata/{collection_id}")

    async def has_metadata(self, rating_key: str) -> bool:
        """Whether Plex still holds the item, collection or season."""
        response = await self._request(
            "GET", f"/library/metadata/{rating_key}", answered={404}
        )
        return response.status_code != HTTPStatus.NOT_FOUND

    async def set_collection_members(
        self,
        collection_id: str,
        member_ids: list[str],
        order: CollectionOrder,
        *,
        append: bool = False,
    ) -> MemberWrite:
        """Use Plex's item endpoints; children is a read-only listing."""
        current_ids = await self.get_collection_member_ids(collection_id)
        change = MemberChange.between(current_ids, member_ids, append=append)
        wanted = change.wanted
        if change.additions:
            await self._request(
                "PUT",
                f"/library/collections/{collection_id}/items",
                params={"uri": await self._collection_uri(change.additions)},
            )
        for item in change.removals:
            await self._request(
                "DELETE", f"/library/collections/{collection_id}/items/{item}"
            )
        removed = set(change.removals)
        server_order = [
            *(item for item in current_ids if item not in removed),
            *change.additions,
        ]
        if order not in PLEX_COLLECTION_SORTS and server_order != wanted:
            settled = longest_ordered_run(server_order, wanted)
            # Each move puts an item after its predecessor, so moving in the
            # wanted order leaves every earlier item where it belongs.
            for position, item in enumerate(wanted):
                if item in settled:
                    continue
                await self._request(
                    "PUT",
                    f"/library/collections/{collection_id}/items/{item}/move",
                    params={"after": wanted[position - 1]} if position else {},
                )
        return change.write

    async def update_collection_details(
        self, collection_id: str, section_id: str, details: CollectionDetails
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
            await self._request(
                "PUT", f"/library/metadata/{collection_id}", params=fields
            )
        else:
            await self._edit_collection_fields(section_id, collection_id, title, fields)
        prefs: dict[str, int] = {"collectionMode": PLEX_COLLECTION_MODES[details.mode]}
        if not details.smart:
            prefs["collectionSort"] = PLEX_COLLECTION_SORTS.get(
                details.order, PLEX_CUSTOM_SORT
            )
        elif details.filtering is not None:
            prefs["collectionFilterBasedOnUser"] = PLEX_COLLECTION_FILTERING[
                details.filtering
            ]
        await self._request(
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
                for row in await self._hubs(path, metadataItemId=collection_id)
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
                await self._request("PUT", f"{path}/{identifier}", params=params)
        elif home or shared or library:
            await self._request(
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
        response = await self._request("PUT", path, params=fields, answered={409})
        if response.status_code != HTTPStatus.CONFLICT:
            return
        wanted = title.casefold()
        if any(
            str(row.get("ratingKey")) != collection_id
            and (row.get("title") or "").casefold() == wanted
            for row in await self.get_collections(section_id)
        ):
            raise self._error(
                httpx2.HTTPStatusError(
                    "409 Conflict", request=response.request, response=response
                )
            )
        await self._request(
            "PUT",
            "/library/optimize",
            params={"async": 0},
            timeout=_OPTIMIZE_TIMEOUT,
        )
        await self._request("PUT", path, params=fields)

    async def upload_collection_art(
        self, collection_id: str, art_type: ArtType, image_bytes: bytes, mime_type: str
    ) -> None:
        """Upload bytes rather than asking Plex to fetch an arbitrary URL."""
        await self._request(
            "POST",
            f"/library/metadata/{collection_id}/{_ARTWORK_LISTING[art_type]}",
            content=image_bytes,
            headers={"Content-Type": mime_type},
        )
