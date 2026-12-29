"""The runtime's media-server providers, one for each configured server."""

lazy import logging
lazy from collections.abc import Awaitable, Callable, Mapping
lazy from functools import partial
lazy from typing import Any

lazy from overture.config import MediaServerConfig, Settings
lazy from overture.domain import ServerType
lazy from overture.media_servers.base import BaseMediaServerProvider
lazy from overture.media_servers.emby.provider import EmbyProvider
lazy from overture.media_servers.errors import MediaServerError
lazy from overture.media_servers.jellyfin.provider import JellyfinProvider
lazy from overture.media_servers.plex.provider import PlexProvider
lazy from overture.schemas.job_log import LogServer
lazy from overture.utils.errors import ConflictError

logger = logging.getLogger(__name__)

#: Why server-bound work is refused under MEDIA_SERVERS=none.
NO_MEDIA_SERVER = "No media server is configured"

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
    library finds its server's provider.
    """

    def __init__(self, *, app_config: Settings) -> None:
        self._app_config = app_config
        #: Each configured server's provider by the server's number, the lead first.
        self._providers: dict[int, Provider] = {}

    @property
    def servers(self) -> tuple[MediaServerConfig, ...]:
        """The configured servers, the lead first."""
        return self._app_config.MEDIA_SERVERS

    @property
    def configured(self) -> bool:
        """Whether any media server is configured; MEDIA_SERVERS=none has none."""
        return bool(self.servers)

    def require_configured(self) -> None:
        """Refuse server-bound work under MEDIA_SERVERS=none.

        Raises:
            ConflictError: When no media server is configured.
        """
        if not self.configured:
            raise ConflictError(NO_MEDIA_SERVER)

    def attach(self, ids: Mapping[str, int]) -> None:
        """Build each configured server's provider; *ids* are numbers by server key."""
        self._providers = {
            ids[server.key]: _PROVIDERS[server.type](
                server, server_id=ids[server.key], app_config=self._app_config
            )
            for server in self.servers
        }

    def server_ids(self) -> list[int]:
        """The configured servers' database numbers, the lead first."""
        return list(self._providers)

    def providers(self) -> list[Provider]:
        """Every configured server's provider, the lead first."""
        return list(self._providers.values())

    def find(self, server_id: int) -> Provider | None:
        """The provider of a server, ``None`` when it is not configured any more."""
        return self._providers.get(server_id)

    def get(self, server_id: int) -> Provider:
        """Return the provider of the server the database numbers *server_id*.

        Raises:
            ConflictError: When that server is not configured.
        """
        if (provider := self.find(server_id)) is not None:
            return provider
        self.require_configured()
        raise ConflictError(
            "That media server is no longer configured in MEDIA_SERVERS"
        )

    def listen(self, listener: Callable[[Provider], None]) -> None:
        """Call *listener* with a server's provider when its health changes."""
        for provider in self.providers():
            provider.health.listen(partial(listener, provider))

    async def answers[T](
        self, ask: Callable[[Provider], Awaitable[T]]
    ) -> list[tuple[Provider, T]]:
        """What each configured server answers *ask*, the lead first.

        A server that does not answer is left out, unless none does.

        Raises:
            MediaServerError: When no server answers.
        """
        answers: list[tuple[Provider, T]] = []
        failure: MediaServerError | None = None
        for provider in self.providers():
            try:
                await provider.require_reachable()
                answers.append((provider, await ask(provider)))
            except MediaServerError as exc:
                logger.warning("%s left out: %s", provider.server.title, exc)
                failure = exc
        if not answers and failure is not None:
            raise failure
        return answers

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
        """Close every provider's HTTP client."""
        for provider in self.providers():
            await provider.close()
