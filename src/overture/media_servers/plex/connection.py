"""The connection to a Plex server, by a secure address where it has one."""

lazy import asyncio
lazy import logging
lazy import urllib.parse
lazy from collections.abc import Collection
lazy from ipaddress import IPv4Address
lazy from typing import Any, ClassVar, Unpack, override

lazy import httpx2

lazy from overture.config import MediaServerConfig
lazy from overture.domain import ArtType
lazy from overture.integrations.http import QueryParams, RequestOptions, create_client
lazy from overture.media_servers.connection import MediaServerConnection
lazy from overture.media_servers.errors import (
    MediaServerError,
    MediaServerUnavailableError,
)
lazy from overture.media_servers.wire import (
    PLEX_ITEMS,
    PlexMetadata,
    PlexResource,
    plex_items,
    plex_machine_identifier,
    plex_page,
    plex_resources,
    wire_object,
)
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
#: The artwork listing that offers each art type's alternatives.
ARTWORK_LISTING = frozendict(
    {
        ArtType.POSTER: "posters",
        ArtType.SEASON_POSTER: "posters",
        ArtType.BACKGROUND: "arts",
    }
)
#: The port Plex listens on unless it is told otherwise.
_PLEX_PORT = 32400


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


class PlexConnection(MediaServerConnection):
    """Requests to the Plex Media Server API."""

    _PAGE_PARAMETERS: ClassVar[tuple[str, str]] = (
        "X-Plex-Container-Start",
        "X-Plex-Container-Size",
    )
    _ROWS_KEY: ClassVar[str] = "Metadata"
    _page = staticmethod(plex_page)

    def __init__(
        self,
        server: MediaServerConfig,
        *,
        transport: httpx2.AsyncBaseTransport | None = None,
    ) -> None:
        super().__init__(server, transport=transport)
        #: The server's ID, known once a client is connected to it.
        self._machine_id = ""

    @property
    @override
    def auth_headers(self) -> dict[str, str]:
        """Authenticate with the configured Plex token."""
        return {"X-Plex-Token": self.server.api_key.get_secret_value()}

    @override
    async def identify(self) -> str:
        return plex_machine_identifier(await self.get("/identity"))

    async def machine_id(self) -> str:
        """Return the ID of the server connected to."""
        await self.client()
        return self._machine_id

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
        identity = await self._identify_at(configured, verify=verify)
        if identity and (
            (parsed.scheme == "https" and verify) or parsed.hostname in LOOPBACK_HOSTS
        ):
            self._machine_id = identity
            return None

        servers = await self._account_servers()
        machine_id = identity or _server_at(servers, configured)
        server = next(
            (s for s in servers if s.get("clientIdentifier") == machine_id), None
        )
        if machine_id and server:
            self._machine_id = machine_id
            candidates = _secure_candidates(server, self.server)
            # Probe every address at once but take the most preferred one that
            # proves the server's identity under a verified certificate.
            probes = [
                asyncio.create_task(self._identify_at(candidate, verify=True))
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
            self._machine_id = identity
            return None
        raise MediaServerUnavailableError("Media server is unavailable")

    async def _identify_at(self, origin: str, *, verify: bool) -> str | None:
        """Return the machine identifier the server at *origin* reports."""
        try:
            async with create_client(
                base_url=origin,
                verify=verify,
                headers=dict(_CLIENT_HEADERS),
                transport=self._transport,
            ) as client:
                response = await client.get("/identity")
                response.raise_for_status()
                return plex_machine_identifier(self.container(response))
        except (httpx2.HTTPError, MediaServerError, ValueError) as exc:
            logger.debug("Plex did not identify itself: %s", exc)
            return None

    async def _account_servers(self) -> list[PlexResource]:
        """Return the media servers the token's account owns, or none."""
        try:
            async with create_client(
                headers={**_CLIENT_HEADERS, **self.auth_headers},
                transport=self._transport,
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
        return str((await self.client()).base_url).rstrip("/")

    @override
    async def _create_client(self) -> httpx2.AsyncClient:
        """Build an authenticated Plex client, preferring a secure origin."""
        base_url = await self.resolve_secure_url() or self.server.url
        return create_client(
            base_url=base_url,
            transport=self._transport,
            verify=self.server.verify_tls_for(base_url),
            headers={**_CLIENT_HEADERS, **self.auth_headers},
        )

    @override
    async def get(self, path: str, **options: Unpack[RequestOptions]) -> dict[str, Any]:
        """Perform a retrying GET request and return the container it answers with."""
        return self.container(await self.request("GET", path, **options))

    @classmethod
    def container(cls, response: httpx2.Response) -> dict[str, Any]:
        """Return the ``MediaContainer`` of a JSON answer, with the page it holds.

        Plex names the page in headers, in the container or in both.
        """
        container = wire_object(wire_object(cls.read(response)).get("MediaContainer"))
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
                if container.setdefault(field, value) != value:
                    raise MediaServerError(
                        "Plex returned conflicting pagination metadata"
                    )
        return container

    async def items(
        self, path: str, params: QueryParams | None = None
    ) -> list[PlexMetadata]:
        """Return every page of a listing."""
        return await self.pages(path, PLEX_ITEMS, identity="ratingKey", params=params)

    async def metadata(
        self, rating_key: str, *, include_fields: str | None = None
    ) -> PlexMetadata | None:
        """Return the item's metadata, with *include_fields* added, or None."""
        params = {"includeFields": include_fields} if include_fields else None
        items = plex_items(
            await self.get(f"/library/metadata/{rating_key}", params=params)
        )
        return items[0] if items else None

    async def theme_id(self, rating_key: str) -> str | None:
        """Return the version of the item's theme, or ``None`` without one."""
        metadata = await self.metadata(rating_key, include_fields="theme")
        theme = metadata.get("theme") if metadata else None
        return str(theme) if theme else None

    async def unlock(self, rating_key: str, fields: Collection[str]) -> None:
        """Unlock *fields* (``thumb``, ``art``, ``theme``) for a refresh to replace."""
        if fields:
            await self.request(
                "PUT",
                f"/library/metadata/{rating_key}",
                params={f"{field}.locked": "0" for field in sorted(fields)},
            )

    async def asset_url(self, path: str) -> str:
        """Return the absolute URL of a Plex asset path."""
        if path.startswith("/") and not path.startswith("//"):
            return f"{await self.base_url()}{path}"
        parsed = urllib.parse.urlsplit(path)
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or parsed.username
        ):
            raise MediaServerError("Plex returned an invalid asset URL")
        return path
