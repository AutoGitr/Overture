"""MDBList list resolution is bounded, authenticated, and fixed to one origin."""

lazy import httpx2
lazy import pytest
lazy from pydantic import SecretStr

lazy from overture.config import Settings
lazy from overture.domain import MediaType
lazy from overture.integrations.mdblist import MDBListClient
lazy from overture.schemas.validators import mdblist_identifier
lazy from overture.utils.errors import ConflictError, UpstreamError
lazy from tests.helpers.http_mock import mock_client_factory


@pytest.mark.parametrize(
    "value",
    [
        "https://evil.test/lists/user/list",
        "https://mdblist.com/lists/user/list?apikey=secret",
        "user/../list",
        "/lists/1",
        "https://mdblist.com@evil.test/lists/user/list",
        "user/list%2Fsecret",
    ],
)
def test_identifiers_cannot_change_origin_or_carry_credentials(value: str) -> None:
    with pytest.raises(ValueError, match="Use an MDBList"):
        mdblist_identifier(value)


async def test_list_pages_preserve_source_rank_and_deduplicate(
    app_config: Settings,
) -> None:
    app_config.MDBLIST_API_KEY = SecretStr("private-key")
    offsets: list[str] = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        assert request.url.host == "api.mdblist.com"
        assert request.url.path == "/lists/user/list/items"
        assert request.url.params["apikey"] == "private-key"
        offset = request.url.params["offset"]
        offsets.append(offset)
        movies = (
            [{"id": i} for i in range(1, 1001)]
            if offset == "0"
            else [{"id": 1000}, {"id": 1001}]
        )
        return httpx2.Response(200, json={"movies": movies, "shows": []})

    factory, _transport = mock_client_factory(handle)
    client = MDBListClient(app_config=app_config, client_factory=factory)
    try:
        assert await client.tmdb_ids(
            "https://mdblist.com/lists/user/list/", MediaType.MOVIE
        ) == list(range(1, 1002))
        assert offsets == ["0", "1000"]
    finally:
        await client.close()


@pytest.mark.parametrize(
    "payload",
    [
        {"error": "Unavailable"},
        {"movies": [{"id": -1}]},
        {"movies": [{"id": 1}] * 1000},
    ],
)
async def test_invalid_or_repeated_pages_fail_before_membership_changes(
    app_config: Settings, payload: object
) -> None:
    app_config.MDBLIST_API_KEY = SecretStr("private-key")
    factory, _transport = mock_client_factory(
        lambda _: httpx2.Response(200, json=payload)
    )
    client = MDBListClient(app_config=app_config, client_factory=factory)
    try:
        with pytest.raises(UpstreamError):
            await client.tmdb_ids("42", MediaType.MOVIE)
    finally:
        await client.close()


async def test_missing_key_is_actionable_without_a_network_request(
    app_config: Settings,
) -> None:
    client = MDBListClient(app_config=app_config)
    with pytest.raises(ConflictError, match="MDBLIST_API_KEY"):
        await client.tmdb_ids("42", MediaType.SHOW)
    await client.close()


@pytest.mark.parametrize(
    ("value", "identifier"),
    [
        (
            "https://mdblist.com/lists/linaspurinis/top-watched",
            "linaspurinis/top-watched",
        ),
        ("236084", "236084"),
    ],
)
def test_lists_resolve_to_api_lists(value: str, identifier: str) -> None:
    assert mdblist_identifier(value) == identifier


@pytest.mark.parametrize(
    "value",
    [
        "https://mdblist.com/franchises/marvel-cinematic-universe/",
        "https://mdblist.com/franchises/collection/234/",
    ],
)
def test_franchise_pages_are_refused_with_what_works_instead(value: str) -> None:
    with pytest.raises(ValueError, match="TMDB franchise condition"):
        mdblist_identifier(value)


def test_official_lists_are_refused_by_name() -> None:
    with pytest.raises(ValueError, match="official lists"):
        mdblist_identifier("https://mdblist.com/lists/official/movies/trending")


async def test_list_search_returns_public_lists_from_the_fixed_origin(
    app_config: Settings,
) -> None:
    app_config.MDBLIST_API_KEY = SecretStr("private-key")

    def handle(request: httpx2.Request) -> httpx2.Response:
        assert (request.url.host, request.url.path) == (
            "api.mdblist.com",
            "/lists/search",
        )
        assert request.url.params["query"] == "top"
        assert request.url.params["apikey"] == "private-key"
        return httpx2.Response(
            200,
            json=[
                {"id": 2194, "name": "Top Movies", "user_name": "gary", "items": 10},
                {"id": 7, "name": "Unowned", "slug": "unowned", "likes": 3},
            ],
        )

    factory, _transport = mock_client_factory(handle)
    client = MDBListClient(app_config=app_config, client_factory=factory)
    try:
        found = await client.search_lists("top")
    finally:
        await client.close()

    assert [
        (entry.id, entry.name, entry.user_name, entry.items) for entry in found
    ] == [
        (2194, "Top Movies", "gary", 10),
        (7, "Unowned", None, None),
    ]


async def test_a_failed_list_search_says_so(app_config: Settings) -> None:
    app_config.MDBLIST_API_KEY = SecretStr("private-key")
    factory, _transport = mock_client_factory(
        lambda _request: httpx2.Response(200, json={"error": "Unavailable"})
    )
    client = MDBListClient(app_config=app_config, client_factory=factory)
    try:
        with pytest.raises(UpstreamError, match="could not search"):
            await client.search_lists("top")
    finally:
        await client.close()


async def test_a_list_description_is_read_from_its_list(app_config: Settings) -> None:
    app_config.MDBLIST_API_KEY = SecretStr("private-key")

    def handle(request: httpx2.Request) -> httpx2.Response:
        assert request.url.path == "/lists/user/list"
        return httpx2.Response(200, json=[{"id": 1, "description": " Picks. "}])

    factory, _transport = mock_client_factory(handle)
    client = MDBListClient(app_config=app_config, client_factory=factory)
    try:
        assert await client.description("https://mdblist.com/lists/user/list") == (
            "Picks."
        )
    finally:
        await client.close()


async def test_a_list_has_no_description_without_a_key(app_config: Settings) -> None:
    client = MDBListClient(app_config=app_config)
    assert await client.description("42") is None
    await client.close()


async def test_a_list_that_fails_or_never_ends_is_reported(
    app_config: Settings,
) -> None:
    app_config.MDBLIST_API_KEY = SecretStr("private-key")

    def handle(request: httpx2.Request) -> httpx2.Response:
        if not request.url.path.endswith("/items"):
            return httpx2.Response(404)
        offset = int(request.url.params["offset"])
        page = [{"id": offset + index} for index in range(1, 1001)]
        return httpx2.Response(200, json={"movies": page})

    factory, _transport = mock_client_factory(handle)
    client = MDBListClient(app_config=app_config, client_factory=factory)
    try:
        with pytest.raises(UpstreamError, match="could not describe the list"):
            await client.description("user/list")
        with pytest.raises(UpstreamError, match="exceeded the supported list size"):
            await client.tmdb_ids("user/list", MediaType.MOVIE)
    finally:
        await client.close()
