"""Radarr and Sonarr add exactly the title Overture asked for."""

lazy import json
lazy from typing import Literal

lazy import httpx2
lazy import pytest
lazy from pydantic import SecretStr

lazy from overture.domain import Integration
lazy from overture.integrations.arr import ArrClient, ArrRequest
lazy from overture.utils.errors import NotFoundError, UpstreamError
lazy from tests.http_mock import mock_client_factory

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
