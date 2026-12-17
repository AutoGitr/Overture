"""Radarr and Sonarr add exactly the title Overture asked for."""

lazy import json
lazy from typing import Literal

lazy import httpx2
lazy import pytest
lazy from pydantic import SecretStr

lazy from overture.domain import Integration
lazy from overture.integrations.arr import ArrClient, ArrRequest, ArrTagMatches
lazy from overture.utils.errors import (
    ConflictError,
    NotFoundError,
    UnavailableError,
    UpstreamError,
)
lazy from tests.helpers.http_mock import (
    MockHandler,
    RecordingMockTransport,
    mock_client_factory,
)

_REQUEST = ArrRequest(root_folder="/media", quality_profile_id=4, search=False)


def _client(
    kind: Literal[Integration.RADARR, Integration.SONARR],
    results: list[dict[str, object]],
) -> tuple[ArrClient, list[dict[str, object]]]:
    added: list[dict[str, object]] = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        if request.method == "POST":
            added.append(json.loads(request.content))
            return httpx2.Response(201, json={})
        return httpx2.Response(200, json=results)

    factory, _transport = mock_client_factory(handle)
    client = ArrClient(
        kind=kind,
        base_url="http://arr.test",
        api_key=SecretStr("key"),
        client_factory=factory,
    )
    return client, added


@pytest.mark.parametrize(
    ("kind", "field"), [(Integration.RADARR, "tmdbId"), (Integration.SONARR, "tvdbId")]
)
async def test_add_skips_search_results_for_other_titles(
    kind: Literal[Integration.RADARR, Integration.SONARR], field: str
) -> None:
    client, added = _client(
        kind, [{field: 999, "title": "Another"}, {field: 603, "title": "Wanted"}]
    )
    try:
        await client.add(603, _REQUEST)
    finally:
        await client.close()
    assert [(body[field], body["title"]) for body in added] == [(603, "Wanted")]
    assert added[0]["rootFolderPath"] == "/media"


async def test_add_refuses_when_no_result_has_the_id() -> None:
    client, added = _client(Integration.RADARR, [{"tmdbId": 999, "title": "Another"}])
    try:
        with pytest.raises(NotFoundError, match="does not know this title"):
            await client.add(603, _REQUEST)
    finally:
        await client.close()
    assert added == []


async def test_add_keeps_the_lookup_tags_and_adds_the_requested_ones() -> None:
    client, added = _client(
        Integration.RADARR, [{"tmdbId": 603, "title": "Wanted", "tags": [2]}]
    )
    try:
        await client.add(603, ArrRequest("/media", 4, search=False, tag_ids=(7,)))
    finally:
        await client.close()
    assert added[0]["tags"] == [2, 7]


@pytest.mark.parametrize(
    "answer",
    [
        httpx2.Response(200, text="<html>Sign in</html>"),
        httpx2.Response(200, json={"title": "Not a list"}),
    ],
)
async def test_an_answer_that_is_not_a_lookup_is_reported_as_the_servers(
    answer: httpx2.Response,
) -> None:
    factory, _transport = mock_client_factory(lambda _: answer)
    client = ArrClient(
        kind=Integration.RADARR,
        base_url="http://arr.test",
        api_key=SecretStr("key"),
        client_factory=factory,
    )
    try:
        with pytest.raises(UpstreamError):
            await client.add(603, _REQUEST)
    finally:
        await client.close()


async def test_titles_and_root_folders_are_read_as_the_server_names_them() -> None:
    def handle(request: httpx2.Request) -> httpx2.Response:
        if request.url.path == "/api/v3/rootfolder":
            return httpx2.Response(200, json=[{"path": "/data/movies/"}])
        return httpx2.Response(
            200,
            json=[{"id": 7, "tmdbId": 603, "path": "/data/movies/The Matrix (1999)"}],
        )

    factory, _transport = mock_client_factory(handle)
    client = ArrClient(
        kind=Integration.RADARR,
        base_url="http://arr.test",
        api_key=SecretStr("key"),
        client_factory=factory,
    )
    try:
        assert await client.root_folders() == ["/data/movies/"]
        [title] = await client.titles()
    finally:
        await client.close()
    assert (title.tmdb_id, title.path) == (603, "/data/movies/The Matrix (1999)")


def _serving(
    kind: Literal[Integration.RADARR, Integration.SONARR],
    handle: MockHandler,
    *,
    key: str = "key",
) -> tuple[ArrClient, RecordingMockTransport]:
    factory, transport = mock_client_factory(handle)
    client = ArrClient(
        kind=kind,
        base_url="http://arr.test",
        api_key=SecretStr(key),
        client_factory=factory,
    )
    return client, transport


async def test_tagged_titles_give_the_external_ids_the_server_knows() -> None:
    answers: dict[str, list[dict[str, object]]] = {
        "/api/v3/tag": [{"id": 2, "label": "Kids "}, {"id": 1, "label": "4k"}],
        "/api/v3/movie": [
            {"id": 1, "tmdbId": 603, "imdbId": "tt0133093", "tags": [2]},
            {"id": 2, "tmdbId": 0, "imdbId": "", "tags": [2, 1]},
            {"id": 3, "tmdbId": 604, "tags": [1]},
        ],
    }
    client, transport = _serving(
        Integration.RADARR,
        lambda request: httpx2.Response(200, json=answers[request.url.path]),
    )
    try:
        assert [tag.label for tag in await client.list_tags()] == ["4k", "Kids"]
        assert await client.external_ids_for_tags([" kids"]) == ArrTagMatches(
            tmdb_ids=(603,), imdb_ids=("tt0133093",)
        )
        read = transport.call_count
        assert await client.external_ids_for_tags(["gone"]) == ArrTagMatches()
    finally:
        await client.close()
    # A tag no title can carry needs no library.
    assert transport.call_count == read + 1


async def test_a_tag_is_made_once_and_set_on_the_kinds_own_titles() -> None:
    bodies: list[tuple[str, str, object]] = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        if request.method == "GET":
            return httpx2.Response(200, json=[{"id": 3, "label": "overture"}])
        body = json.loads(request.content)
        bodies.append((request.method, request.url.path, body))
        return httpx2.Response(
            200, json={"id": 8, **body} if request.method == "POST" else None
        )

    client, _ = _serving(Integration.SONARR, handle)
    try:
        assert await client.tag_id("Overture") == 3
        assert await client.tag_id("new") == 8
        await client.edit_tag(8, [], add=True)
        await client.edit_tag(8, [5, 6], add=True)
        await client.edit_tag(8, [5], add=False)
    finally:
        await client.close()
    assert bodies == [
        ("POST", "/api/v3/tag", {"label": "new"}),
        (
            "PUT",
            "/api/v3/series/editor",
            {"seriesIds": [5, 6], "tags": [8], "applyTags": "add"},
        ),
        (
            "PUT",
            "/api/v3/series/editor",
            {"seriesIds": [5], "tags": [8], "applyTags": "remove"},
        ),
    ]


async def test_options_name_the_profiles_in_order() -> None:
    client, _ = _serving(
        Integration.RADARR,
        lambda _: httpx2.Response(
            200, json=[{"id": 2, "name": "ultra"}, {"id": 1, "name": "HD"}]
        ),
    )
    try:
        options = await client.options()
    finally:
        await client.close()
    assert [profile.label for profile in options.quality_profiles] == ["HD", "ultra"]


async def test_a_failure_says_whether_the_server_refused_or_never_answered() -> None:
    def offline(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("refused", request=request)

    refusing, _ = _serving(Integration.RADARR, lambda _: httpx2.Response(401))
    silent, _ = _serving(Integration.SONARR, offline)
    unset, unset_transport = _serving(
        Integration.RADARR, lambda _: httpx2.Response(200), key=""
    )
    try:
        with pytest.raises(UpstreamError, match="refused the request"):
            await refusing.titles()
        with pytest.raises(UnavailableError, match="Could not reach Sonarr"):
            await silent.titles()
        assert not unset.configured
        with pytest.raises(ConflictError, match="RADARR_URL and RADARR_API_KEY"):
            await unset.list_tags()
    finally:
        await refusing.close()
        await silent.close()
        await unset.close()
    assert not unset_transport.called


async def test_a_tag_the_server_answers_unreadably_for_is_its_failure() -> None:
    def handle(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, json={} if request.method == "POST" else [])

    factory, _transport = mock_client_factory(handle)
    client = ArrClient(
        kind=Integration.RADARR,
        base_url="http://arr.test",
        api_key=SecretStr("key"),
        client_factory=factory,
    )
    try:
        with pytest.raises(UpstreamError, match="Radarr returned an unreadable tag"):
            await client.tag_id("overture")
    finally:
        await client.close()
