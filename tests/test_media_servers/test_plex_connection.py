"""Reaching a Plex server by an address its certificate names."""

lazy from dataclasses import dataclass, field
lazy from typing import Any

lazy import httpx2
lazy import pytest
lazy from pydantic import SecretStr

lazy from overture.config import Settings
lazy from overture.domain import ServerType
lazy from overture.media_servers.errors import MediaServerError
lazy from overture.media_servers.plex.connection import PlexConnection
lazy from tests.helpers.http_mock import RecordingMockTransport
lazy from tests.helpers.media_servers import configure, server_of

PLEX_TV = "https://plex.tv/api/v2/resources?includeHttps=1"
HOME = "http://plex.test:32400"
SECURE = "https://server.example.plex.direct:32400"
BY_IP = "https://192.168.50.60:32401"

type Reply = httpx2.HTTPError | int | list[Any] | str


def _connection(
    app_config: Settings, url: str, replies: dict[str, Reply]
) -> tuple[PlexConnection, RecordingMockTransport]:
    """A connection to a server at *url* where *replies* say what answers what.

    An origin replies with the ID of the machine there, another address with JSON
    or a status; an address without a reply is unreachable. An ID is asked for
    without credentials.
    """
    configure(app_config, type=ServerType.PLEX, url=url, api_key=SecretStr("token"))

    def handle(request: httpx2.Request) -> httpx2.Response:
        address = str(request.url).removesuffix("/identity")
        assert "attacker" not in address
        assert "friend" not in address
        reply = replies.get(address, httpx2.ConnectError("no route to host"))
        if isinstance(reply, httpx2.HTTPError):
            raise reply
        if isinstance(reply, str):
            assert "X-Plex-Token" not in request.headers or address == url
            machine = {"machineIdentifier": reply}
            return httpx2.Response(200, json={"MediaContainer": machine})
        if isinstance(reply, int):
            return httpx2.Response(reply, headers={"Location": "https://attacker.test"})
        return httpx2.Response(200, json=reply)

    transport = RecordingMockTransport(handle)
    return PlexConnection(server_of(app_config), transport=transport), transport


def _server(machine: str, *connections: dict[str, Any], **more: Any) -> dict[str, Any]:
    """A server the account owns, as plex.tv lists it."""
    return {
        "provides": "server",
        "clientIdentifier": machine,
        "owned": True,
        "connections": list(connections),
        **more,
    }


def _at(address: str, name: str, port: int = 32400) -> dict[str, Any]:
    host = f"{address.replace('.', '-')}.{name}.plex.direct"
    uri = f"https://{host}:{port}"
    return {"address": address, "port": port, "uri": uri, "local": True}


@dataclass
class Case:
    """Where Plex is configured, and what plex.tv and each address answer."""

    configured: str
    listed: list[Any] | int
    expected: str | None
    answers: dict[str, Reply] = field(default_factory=dict[str, "Reply"])


CASES = {
    "its own address, of what the account lists": Case(
        HOME,
        [
            _server("other", {"uri": SECURE}),
            _server(
                "machine",
                {"uri": "https://server.plex.direct.attacker.test:32400"},
                {"uri": SECURE},
                provides="server,client",
            ),
        ],
        SECURE,
        {HOME: "machine", SECURE: "machine"},
    ),
    # Plex's certificate names only plex.direct hosts, so verified TLS to the
    # configured IP fails; Docker's port mapping hides that IP from plex.tv.
    "the configured IP under the certificate's name": Case(
        BY_IP,
        [
            _server("shared", _at("192.168.50.60", "friend", 32401), owned=False),
            _server("machine", _at("172.17.0.2", "mine")),
        ],
        "https://192-168-50-60.mine.plex.direct:32401",
        {"https://192-168-50-60.mine.plex.direct:32401": "machine"},
    ),
    # "Required" secure connections refuse plain HTTP.
    "the server listed at the configured address": Case(
        "http://192.168.1.20:32400",
        [
            _server("first", _at("192.168.1.10", "first")),
            _server("second", _at("192.168.1.20", "second")),
        ],
        "https://192-168-1-20.second.plex.direct:32400",
        {
            "http://192.168.1.20:32400": 403,
            "https://192-168-1-20.second.plex.direct:32400": "second",
        },
    ),
    "the first local address that answers": Case(
        HOME,
        [
            _server(
                "machine",
                {"uri": SECURE, "local": False},
                _at("10.0.0.5", "example"),
                _at("192.168.1.5", "example"),
            )
        ],
        "https://192-168-1-5.example.plex.direct:32400",
        {
            HOME: "machine",
            SECURE: "machine",
            "https://192-168-1-5.example.plex.direct:32400": "machine",
        },
    ),
    "no address another machine answers at": Case(
        HOME,
        [_server("machine", {"uri": SECURE})],
        None,
        {HOME: "machine", SECURE: "impostor"},
    ),
    "no address that redirects": Case(
        HOME,
        [_server("machine", {"uri": SECURE})],
        None,
        {HOME: "machine", SECURE: 302},
    ),
    "none where plex.tv lists no secure one": Case(
        HOME, [_server("machine", {"uri": HOME})], None, {HOME: "machine"}
    ),
    "none where plex.tv does not answer": Case(HOME, 503, None, {HOME: "machine"}),
}


@pytest.mark.parametrize("case", CASES.values(), ids=CASES)
async def test_plex_is_upgraded_to(case: Case, app_config: Settings) -> None:
    api, transport = _connection(
        app_config, case.configured, {PLEX_TV: case.listed, **case.answers}
    )

    assert await api.base_url() == (case.expected or case.configured)

    assert await api.machine_id() in {"machine", "second"}
    assert app_config.is_trusted_media_server_url(f"{SECURE}/photo") is (
        case.expected == SECURE
    )
    if case.expected:
        assert app_config.is_trusted_media_server_url(f"{case.expected}/photo")
        assert api.server.verify_tls_for(f"{case.expected}/photo")
    assert not app_config.is_trusted_media_server_url(
        "https://another.example.plex.direct:32400/photo"
    )
    assert transport.called
    await api.close()


async def test_a_verified_https_address_is_kept_without_asking_plex_tv(
    app_config: Settings,
) -> None:
    url = "https://plex.example.com"
    api, transport = _connection(app_config, url, {url: "machine"})

    assert await api.base_url() == url
    assert await api.machine_id() == "machine"
    assert {request.url.host for request in transport.requests} == {"plex.example.com"}
    await api.close()


async def test_a_server_that_was_down_is_connected_to_once_it_is_up(
    app_config: Settings,
) -> None:
    replies: dict[str, Reply] = {PLEX_TV: 503}
    api, _ = _connection(app_config, HOME, replies)

    with pytest.raises(MediaServerError, match="unavailable"):
        await api.identify()
    replies[HOME] = "machine"

    assert await api.identify() == "machine"
    await api.close()


@pytest.mark.parametrize(
    ("url", "origin"),
    [
        (f"{SECURE}/", SECURE),
        ("http://server.example.plex.direct:32400", ""),
        ("https://plex.direct:32400", ""),
        ("https://server.plex.direct.attacker.test:32400", ""),
        ("https://server.plex.direct:32400/path", ""),
        ("https://server.plex.direct:32400?token=x", ""),
    ],
)
def test_only_a_bare_plex_direct_origin_is_taken(
    app_config: Settings, url: str, origin: str
) -> None:
    configure(app_config, type=ServerType.PLEX)

    assert server_of(app_config).plex_direct_origin(url) == origin
