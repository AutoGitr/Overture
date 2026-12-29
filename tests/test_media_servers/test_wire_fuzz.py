"""Whatever a media server replies, Overture reads it or says the server failed.

A reply is input Overture does not control. A provider whose server replies
with anything shaped like the wire types lists what the replies hold or raises
:class:`MediaServerError`: never another exception, never a hang.
"""

lazy import contextlib
lazy import json

lazy import httpx2
lazy import pytest
lazy from hypothesis import HealthCheck, given, settings
lazy from hypothesis import strategies as st

lazy from overture.config import Settings
lazy from overture.domain import ServerType
lazy from overture.media_servers import wire
lazy from overture.media_servers.errors import MediaServerError
lazy from overture.media_servers.jellyfin.provider import JellyfinProvider
lazy from overture.media_servers.plex.provider import PlexProvider
lazy from tests.helpers.media_servers import TEST_SERVER_ID, configure
lazy from tests.helpers.scripted_servers import PROVIDERS

#: Requests one listing may send before the server stops answering, so a
#: listing that never ends fails instead of hanging.
MAX_REQUESTS = 40

_COUNTS: st.SearchStrategy[int | None] = st.none() | st.integers(min_value=0)
_PLEX: st.SearchStrategy[object] = st.fixed_dictionaries(
    {
        "MediaContainer": st.fixed_dictionaries(
            {},
            optional={
                "Metadata": st.lists(st.from_type(wire.PlexMetadata), max_size=5),
                "Directory": st.lists(st.from_type(wire.PlexSection), max_size=5),
                "size": st.integers(min_value=0),
                "totalSize": _COUNTS,
                "offset": _COUNTS,
            },
        )
    }
)
_FOLDERS: st.SearchStrategy[object] = st.lists(
    st.from_type(wire.MediaBrowserSection), max_size=5
)
_ITEMS: st.SearchStrategy[object] = st.lists(
    st.from_type(wire.MediaBrowserItem), max_size=5
)
_MEDIA_BROWSER: st.SearchStrategy[object] = _FOLDERS | st.fixed_dictionaries(
    {"Items": st.none() | _ITEMS | _FOLDERS},
    optional={"TotalRecordCount": _COUNTS, "StartIndex": _COUNTS},
)


def _json(reply: object) -> bool:
    """Whether JSON can carry *reply*: no server sends an infinite number."""
    try:
        json.dumps(reply, allow_nan=False)
    except ValueError:
        return False
    return True


#: Replies shaped like what each kind of server sends, field types included.
REPLIES: dict[ServerType, st.SearchStrategy[object]] = {
    ServerType.PLEX: _PLEX.filter(_json),
    ServerType.JELLYFIN: _MEDIA_BROWSER.filter(_json),
    ServerType.EMBY: _MEDIA_BROWSER.filter(_json),
}
_FUZZ = settings(
    # The configuration and patches are set up once per test; examples
    # share them, and each builds its own provider.
    suppress_health_check=[HealthCheck.function_scoped_fixture, HealthCheck.too_slow],
)


@pytest.mark.parametrize("kind", list(REPLIES))
@_FUZZ
@given(data=st.data())
async def test_a_provider_lists_what_replies_hold_or_says_the_server_failed(
    kind: ServerType, app_config: Settings, data: st.DataObject
) -> None:
    sent = 0

    def reply(request: httpx2.Request) -> httpx2.Response:
        nonlocal sent
        if request.url.path == "/identity":
            return httpx2.Response(
                200, json={"MediaContainer": {"machineIdentifier": "machine"}}
            )
        sent += 1
        if sent > MAX_REQUESTS:
            return httpx2.Response(503)
        return httpx2.Response(200, json=data.draw(REPLIES[kind]))

    provider = PROVIDERS[kind](
        configure(app_config, type=kind, url="https://server.test"),
        server_id=TEST_SERVER_ID,
        app_config=app_config,
        transport=httpx2.MockTransport(reply),
    )
    try:
        for listing in (
            provider.get_sections,
            provider.collections.list_all,
            lambda: _pages(provider),
        ):
            sent = 0
            with contextlib.suppress(MediaServerError):
                await listing()
    finally:
        await provider.close()


async def _pages(provider: PlexProvider | JellyfinProvider) -> None:
    async for _page in provider.iter_items():
        pass
