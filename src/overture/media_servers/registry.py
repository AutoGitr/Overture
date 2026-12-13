"""The runtime's media-server providers, one for each configured server."""

lazy import logging
lazy from collections.abc import Callable, Mapping
lazy from typing import Any

lazy from overture.config import MediaServerConfig, Settings
lazy from overture.domain import ArtType, ServerType
lazy from overture.jobs.progress_log import LogServer
lazy from overture.media_servers.adapters import ServerSection, ServerWebLinks
lazy from overture.media_servers.base import BaseMediaServerProvider
lazy from overture.media_servers.collections import ServerCollections
lazy from overture.media_servers.emby import EmbyProvider
lazy from overture.media_servers.errors import MediaServerError
lazy from overture.media_servers.health import (
    MediaServerHealth,
    MediaServerHealthTracker,
)
lazy from overture.media_servers.jellyfin import JellyfinProvider
lazy from overture.media_servers.plex import PlexProvider
lazy from overture.utils.errors import ConflictError

logger = logging.getLogger(__name__)

#: Why server-bound work is refused under MEDIA_SERVERS=none.
NO_MEDIA_SERVER = "No media server is configured"

#: A provider whose server has collections Overture can manage.
type CollectionProvider = BaseMediaServerProvider[Any]
#: Any configured server's provider.
type Provider = BaseMediaServerProvider[Any]


def log_server(provider: Provider) -> LogServer:
    """The server *provider* talks to, as job log lines about it name it."""
    return LogServer(provider.server_id, provider.server.title)


#: The provider class that adapts each media server.
_PROVIDERS: frozendict[
    ServerType, type[PlexProvider | JellyfinProvider | EmbyProvider]
] = frozendict(
    {
        ServerType.PLEX: PlexProvider,
        ServerType.JELLYFIN: JellyfinProvider,
        ServerType.EMBY: EmbyProvider,
    }
)


class ProviderRegistry:
    """Own a provider for every configured media server, in MEDIA_SERVERS order.

    The database identifies each server by a number the server roster assigns
    when Overture starts (:meth:`attach`); library IDs carry it, so work on a
    library finds its server's provider. A provider is built the first time its
    server needs one and kept until the runtime closes it.
    """

    def __init__(self, *, app_config: Settings) -> None:
        self._app_config = app_config
        self._ids: dict[str, int] = {}
        self._providers: dict[int, Provider] = {}
        #: Whether each server answered its last request, by server key.
        self._health = {
            server.key: MediaServerHealthTracker() for server in self.servers
        }

    @property
    def servers(self) -> tuple[MediaServerConfig, ...]:
        """The configured servers, the lead first."""
        return self._app_config.MEDIA_SERVERS

    @property
    def configured(self) -> bool:
        """Whether any media server is configured; MEDIA_SERVERS=none has none."""
        return bool(self.servers)

    def attach(self, ids: Mapping[str, int]) -> None:
        """Note the database's number for each configured server, by its key."""
        self._ids = {server.key: ids[server.key] for server in self.servers}

    def server_ids(self) -> list[int]:
        """The configured servers' database numbers, the lead first."""
        return [self._id(server) for server in self.servers]

    def providers(self) -> list[Provider]:
        """Every configured server's provider, the lead first."""
        return [self.get(server_id) for server_id in self.server_ids()]

    def get(self, server_id: int) -> Provider:
        """Return the provider of the server the database numbers *server_id*.

        Raises:
            ConflictError: When that server is not configured.
        """
        if (provider := self._providers.get(server_id)) is not None:
            return provider
        if not self.configured:
            raise ConflictError(NO_MEDIA_SERVER)
        server = next(
            (server for server in self.servers if self._id(server) == server_id), None
        )
        if server is None:
            raise ConflictError(
                "That media server is no longer configured in MEDIA_SERVERS"
            )
        provider = _PROVIDERS[server.type](
            server=server,
            server_id=server_id,
            app_config=self._app_config,
            health=self._health[server.key],
        )
        self._providers[server_id] = provider
        return provider

    def configured_server_id(self, server_id: int) -> bool:
        """Return whether the database's server *server_id* is configured."""
        return server_id in self._ids.values()

    def type_of(self, server_id: int) -> ServerType:
        """Return the kind of a configured server, without building its provider."""
        return self._server(server_id).type

    @staticmethod
    def spans_libraries(server_type: ServerType) -> bool:
        """Whether a kind of server keeps one collection for several libraries."""
        return _PROVIDERS[server_type].collections_span_libraries

    def collections(self, server_id: int) -> ServerCollections:
        """Return the collections of a configured server that keeps them.

        Raises:
            ConflictError: When that server is not configured, or keeps no collections.
        """
        provider = self.get(server_id)
        if provider.collections is None:
            raise ConflictError(
                f"{provider.server.title} does not support collections."
            )
        return provider.collections

    def collection_providers(self) -> list[CollectionProvider]:
        """The providers of servers with collections Overture can manage."""
        return [
            provider
            for provider in self.providers()
            if provider.collections is not None
        ]

    @property
    def collections_supported(self) -> bool:
        """Whether any configured server has collections Overture can manage."""
        return any(_PROVIDERS[server.type].keeps_collections for server in self.servers)

    def health(self, server_key: str) -> MediaServerHealth:
        """Return what a configured server's last request found."""
        return self._health[server_key].current

    def listen(
        self, listener: Callable[[MediaServerConfig, MediaServerHealth], None]
    ) -> None:
        """Call *listener* with a server and its new health when that changes."""
        for server in self.servers:
            self._health[server.key].listen(
                lambda health, server=server: listener(server, health)
            )

    async def require_reachable(self, server_id: int) -> None:
        """Probe a server last seen down, so a run fails once instead of per item.

        Raises:
            MediaServerError: When the server still does not answer.
        """
        provider = self.get(server_id)
        if provider.health.current.down and not await provider.test_connection():
            raise MediaServerError(
                provider.health.current.message
                or f"{provider.server.title} is unreachable"
            )

    async def reachable(self) -> list[Provider]:
        """The configured servers that answer, the lead first.

        Raises:
            MediaServerError: When none of them does.
        """
        reachable: list[Provider] = []
        failure: MediaServerError | None = None
        for provider in self.providers():
            try:
                await self.require_reachable(provider.server_id)
            except MediaServerError as exc:
                logger.warning("%s left out: %s", provider.server.title, exc)
                failure = exc
                continue
            reachable.append(provider)
        if not reachable and failure is not None:
            raise failure
        return reachable

    async def libraries(self) -> list[tuple[Provider, ServerSection]]:
        """Every reachable server's movie and show libraries, the lead's first.

        A server that does not answer is left out, unless none does.

        Raises:
            MediaServerError: When no server answers.
        """
        found: list[tuple[Provider, ServerSection]] = []
        answered = False
        failure: MediaServerError | None = None
        for provider in await self.reachable():
            try:
                sections = await provider.get_sections()
            except MediaServerError as exc:
                logger.warning("%s libraries left out: %s", provider.server.title, exc)
                failure = exc
                continue
            answered = True
            found += [(provider, section) for section in sections]
        if not answered and failure is not None:
            raise failure
        return found

    async def web_links(self) -> list[tuple[Provider, ServerWebLinks]]:
        """Where each reachable server's web app opens items and collections.

        Raises:
            MediaServerError: When no server answers.
        """
        links: list[tuple[Provider, ServerWebLinks]] = []
        failure: MediaServerError | None = None
        for provider in await self.reachable():
            try:
                links.append((provider, await provider.web_links()))
            except MediaServerError as exc:
                logger.warning("%s web links left out: %s", provider.server.title, exc)
                failure = exc
        if not links and failure is not None:
            raise failure
        return links

    async def fetch_server_active_art_url(
        self, server_id: int, server_item_id: str, art_type: ArtType
    ) -> str | None:
        """Return the image URL currently selected on one of the media servers."""
        if not self.configured_server_id(server_id):
            return None
        provider = self.get(server_id)
        try:
            return await provider.get_active_art_url(server_item_id, art_type)
        except MediaServerError as exc:
            logger.debug(
                "Could not read the active %s of %s item %s: %s",
                art_type,
                provider.server.title,
                server_item_id,
                exc,
            )
            return None

    def for_url(self, url: str) -> Provider | None:
        """Return the provider of the server *url* is on, if it is on one."""
        return next(
            (
                provider
                for provider in self.providers()
                if provider.server.is_trusted_url(url)
            ),
            None,
        )

    def download_headers(self, url: str) -> dict[str, str]:
        """Return the credentials of the server *url* is on, if it is on one."""
        provider = self.for_url(url)
        return {} if provider is None else provider.get_download_headers(url)

    async def close(self) -> None:
        """Close provider-owned HTTP clients."""
        for provider in self._providers.values():
            await provider.close()

    def _id(self, server: MediaServerConfig) -> int:
        try:
            return self._ids[server.key]
        except KeyError:
            raise RuntimeError(
                "The server roster has not attached the media servers yet"
            ) from None

    def _server(self, server_id: int) -> MediaServerConfig:
        for server in self.servers:
            if self._id(server) == server_id:
                return server
        raise ConflictError(
            "That media server is no longer configured in MEDIA_SERVERS"
        )
