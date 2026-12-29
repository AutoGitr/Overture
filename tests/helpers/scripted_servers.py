"""Media-server providers over a scripted server, held to the server's published API."""

lazy import re
lazy from collections.abc import Callable
lazy from typing import Any

lazy import httpx2
lazy from pydantic import SecretStr

lazy from overture.config import Settings
lazy from overture.domain import CollectionMode, CollectionOrder, ServerType
lazy from overture.media_servers.adapters import CollectionDetails, ServerItem
lazy from overture.media_servers.emby.provider import EmbyProvider
lazy from overture.media_servers.jellyfin.provider import JellyfinProvider
lazy from overture.media_servers.plex.provider import PlexProvider
lazy from tests.helpers.http_mock import RecordingMockTransport
lazy from tests.helpers.media_servers import TEST_SERVER_ID, configure
lazy from tests.helpers.provider_specs import ProviderSpec

type Answer = Callable[[httpx2.Request], httpx2.Response]

URL = "https://server.test/reverse"
TOKEN = "test-token"
PROVIDERS: dict[ServerType, type[PlexProvider | JellyfinProvider]] = {
    ServerType.PLEX: PlexProvider,
    ServerType.JELLYFIN: JellyfinProvider,
    ServerType.EMBY: EmbyProvider,
}
#: Requests a server answers that its published API leaves out.
_UNPUBLISHED = {
    ServerType.EMBY: re.compile(r"GET /Users"),
    ServerType.PLEX: re.compile(
        r"GET /library/(metadata/\w+/(posters|arts|children|theme)"
        r"|collections/\w+/children|sections/\w+/(resolution|studio|genre))"
        r"|POST /library/metadata/\w+/(themes|posters|arts)"
        r"|DELETE /library/collections/\w+/items/\w+"
        r"|PUT /hubs/sections/\w+/manage/[\w.]+/move"
        # Edits name the fields they write, and filters the fields they test.
        r"|PUT /library/(sections/\w+/all|metadata/\w+(/prefs)?)"
        r"|(GET|POST) /hubs/sections/\w+/manage|GET /library/sections/\w+/all"
    ),
}


_PLEX_LISTINGS = re.compile(r"/library/sections/\w+/(all|collections)")


def answer(payload: object = None, status: int = 200) -> Answer:
    """Answer every request alike."""
    if payload is None:
        return lambda _request: httpx2.Response(status)
    return lambda _request: httpx2.Response(status, json=payload)


def plex_rows(*rows: dict[str, Any], key: str = "Metadata") -> Answer:
    """Answer with a whole Plex listing."""
    size = {"size": len(rows), "totalSize": len(rows)}
    return answer({"MediaContainer": {key: rows, **size}})


def items(*rows: dict[str, Any]) -> Answer:
    """Answer with a whole Jellyfin or Emby listing."""
    return answer({"Items": rows, "TotalRecordCount": len(rows)})


def query(request: httpx2.Request) -> dict[str, str]:
    """The request's parameters, whose names Emby spells with a capital."""
    return {
        name[:1].lower() + name[1:]: value for name, value in request.url.params.items()
    }


def details(**changes: Any) -> CollectionDetails:
    """What a sync sends a collection, with *changes*."""
    fields: dict[str, Any] = {
        "title": "Saga",
        "summary": "",
        "sort_title": "",
        "mode": CollectionMode.DEFAULT,
        "order": CollectionOrder.TITLE_ASC,
        "smart": False,
        "visible_home": False,
        "visible_shared": False,
        "visible_library": False,
        "filtering": None,
        "empty": False,
    }
    return CollectionDetails(**fields | changes)


class Scripted[P: (PlexProvider, JellyfinProvider)]:
    """A provider whose server answers by path from *routes*, and 404 without one.

    Every request has to be one the server's published API describes, carry the
    credentials in its headers and keep them out of its address.
    """

    def __init__(self, kind: ServerType, app_config: Settings) -> None:
        self.kind = kind
        self.server = configure(
            app_config, type=kind, url=URL, api_key=SecretStr(TOKEN)
        )
        self.base = f"{URL}/emby" if kind is ServerType.EMBY else URL
        self.routes: dict[str, Answer] = {
            "/identity": answer({"MediaContainer": {"machineIdentifier": "machine"}}),
            "/System/Info": answer({"Id": "machine"}),
            "/Users": answer(
                [
                    {"Id": "viewer", "Policy": {"IsAdministrator": False}},
                    {"Id": "admin", "Policy": {"IsAdministrator": True}},
                ]
            ),
        }
        self._transport = RecordingMockTransport(self._answer)
        self._spec = ProviderSpec(kind.value, httpx2.URL(self.base).path)
        # The fixture that builds this names the provider its kind has.
        provider: Any = PROVIDERS[kind](
            self.server,
            server_id=TEST_SERVER_ID,
            app_config=app_config,
            transport=self._transport,
        )
        self.provider: P = provider

    def path(self, request: httpx2.Request) -> str:
        """The request's path, below the address of the server's API."""
        return request.url.path.removeprefix(httpx2.URL(self.base).path)

    def _answer(self, request: httpx2.Request) -> httpx2.Response:
        if not str(request.url).startswith(self.base):
            return self.routes.get(str(request.url), answer(status=404))(request)
        path = self.path(request)
        assert TOKEN not in str(request.url)
        assert request.headers["Accept"] == "application/json"
        if path != "/identity":
            assert (
                dict(request.headers).items()
                >= {
                    name.lower(): value
                    for name, value in self.provider.api.auth_headers.items()
                }.items()
            )
        if request.method == "GET" and _PLEX_LISTINGS.fullmatch(path):
            # Plex says it will refuse a section's listing without a page size.
            assert "X-Plex-Container-Size" in request.url.params, path
        unpublished = _UNPUBLISHED.get(self.kind)
        if not (unpublished and unpublished.fullmatch(f"{request.method} {path}")):
            self._spec.check(request)
        return self.routes.get(path, self.routes.get("*", answer(status=404)))(request)

    @property
    def requests(self) -> list[httpx2.Request]:
        """The requests sent, besides those that find out which server it is."""
        return [
            request
            for request in self._transport.requests
            if self.path(request) != "/identity"
        ]

    def sent(self, *methods: str) -> list[tuple[str, str]]:
        """The method and path of the requests sent, *methods* alone if given."""
        return [
            (request.method, self.path(request))
            for request in self.requests
            if not methods or request.method in methods
        ]

    @property
    def writes(self) -> list[tuple[str, str]]:
        """The method and path of each request that changes the server."""
        return self.sent("POST", "PUT", "DELETE")

    async def listing(self, *library_ids: str) -> list[ServerItem]:
        """Every title a sync of the libraries reads."""
        return [
            item
            async for page in self.provider.iter_items(list(library_ids))
            for item in page
        ]
