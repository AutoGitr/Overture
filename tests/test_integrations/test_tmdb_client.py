"""TMDB search, details and collection lookups parse what TMDB returns."""

lazy import re
lazy from typing import Any

lazy import httpx2
lazy import pytest
lazy from pydantic import SecretStr

lazy from overture.config import Settings
lazy from overture.domain import (
    ArtType,
    CatalogMediaType,
    MediaType,
    TmdbChart,
    TmdbLanguageFilter,
    TmdbPersonRole,
    TmdbSearchBy,
)
lazy from overture.integrations.http import RequestLimiter
lazy from overture.integrations.tmdb import (
    TMDBClient,
    TmdbNamed,
    TmdbNamedKind,
    TmdbPerson,
    TmdbSeason,
)
lazy from overture.utils.errors import NotFoundError, UnavailableError, UpstreamError
lazy from tests.helpers.http_mock import mock_client_factory

IMAGE = "https://image.tmdb.org/t/p/original"


def _client(
    app_config: Settings, routes: dict[str, httpx2.Response]
) -> tuple[TMDBClient, Any]:
    def handler(request: httpx2.Request) -> httpx2.Response:
        return routes.get(request.url.path, httpx2.Response(404))

    factory, transport = mock_client_factory(handler)
    app_config.TMDB_READ_ACCESS_TOKEN = SecretStr("test-key")
    client = TMDBClient(
        app_config=app_config,
        client_factory=factory,
        limiter=RequestLimiter(min_interval=0),
    )
    return client, transport


async def test_search_reads_titles_years_and_posters(app_config: Settings) -> None:
    client, transport = _client(
        app_config,
        {
            "/3/search/movie": httpx2.Response(
                200,
                json={
                    "results": [
                        {
                            "id": 603,
                            "title": "The Matrix",
                            "release_date": "1999-03-31",
                            "poster_path": "/matrix.jpg",
                        },
                        {"id": 9, "title": "Undated", "release_date": ""},
                    ]
                },
            ),
            "/3/search/collection": httpx2.Response(
                200, json={"results": [{"id": 2344, "name": "The Matrix Collection"}]}
            ),
        },
    )

    movies = await client.search("movie", "Matrix")
    collections = await client.search("collection", "Matrix")
    # Searches are cached regardless of letter case.
    await client.search("movie", "matrix")
    await client.close()

    assert [(m.tmdb_id, m.title, m.year, m.poster_url) for m in movies] == [
        (603, "The Matrix", 1999, f"{IMAGE}/matrix.jpg"),
        (9, "Undated", None, None),
    ]
    assert [(c.tmdb_id, c.title) for c in collections] == [
        (2344, "The Matrix Collection")
    ]
    assert transport.call_count == 2
    params = transport.requests[0].url.params
    assert params["query"] == "Matrix"
    assert params["include_adult"] == "false"
    # The token is a header, never part of the URL.
    assert "api_key" not in params
    assert transport.requests[0].headers["Authorization"] == "Bearer test-key"


async def test_show_details_carry_external_ids_and_seasons(
    app_config: Settings,
) -> None:
    client, transport = _client(
        app_config,
        {
            "/3/tv/1399": httpx2.Response(
                200,
                json={
                    "id": 1399,
                    "name": "Game of Thrones",
                    "first_air_date": "2011-04-17",
                    "poster_path": "/got.jpg",
                    "backdrop_path": "/got-bg.jpg",
                    "external_ids": {"tvdb_id": 121361, "imdb_id": "tt0944947"},
                    "seasons": [
                        {"season_number": 0, "name": "Specials", "episode_count": 3},
                        {
                            "season_number": 1,
                            "name": "Season 1",
                            "episode_count": 10,
                            "poster_path": "/s1.jpg",
                        },
                        {"season_number": 9, "name": "Announced", "episode_count": 0},
                    ],
                },
            )
        },
    )

    details = await client.get_details(MediaType.SHOW, 1399)
    await client.close()

    assert details is not None
    assert transport.last_request.url.params["append_to_response"] == "external_ids"
    assert (details.title, details.year, details.tvdb_id, details.imdb_id) == (
        "Game of Thrones",
        2011,
        121361,
        "tt0944947",
    )
    assert details.background_url == f"{IMAGE}/got-bg.jpg"
    assert details.tracked_seasons == (
        TmdbSeason(season_num=0, title="Specials", episode_count=3, poster_url=None),
        TmdbSeason(
            season_num=1,
            title="Season 1",
            episode_count=10,
            poster_url=f"{IMAGE}/s1.jpg",
        ),
    )


async def test_facts_carry_external_ids_from_the_same_request(
    app_config: Settings,
) -> None:
    client, transport = _client(
        app_config,
        {
            "/3/configuration/languages": httpx2.Response(200, json=[]),
            "/3/configuration/countries": httpx2.Response(200, json=[]),
            "/3/tv/1399": httpx2.Response(
                200,
                json={
                    "id": 1399,
                    "keywords": {"results": [{"name": "dragon"}]},
                    "external_ids": {"tvdb_id": 121361, "imdb_id": "tt0944947"},
                },
            ),
        },
    )

    facts = await client.get_facts(MediaType.SHOW, 1399, "US")
    await client.close()

    assert facts is not None
    assert (facts.keywords, facts.imdb_id, facts.tvdb_id) == (
        ("dragon",),
        "tt0944947",
        121361,
    )
    [request] = [r for r in transport.requests if r.url.path == "/3/tv/1399"]
    assert request.url.params["append_to_response"] == (
        "keywords,watch/providers,external_ids"
    )


async def test_missing_titles_and_collections_are_none(app_config: Settings) -> None:
    client, _transport = _client(app_config, {})

    assert await client.get_details(MediaType.MOVIE, 1) is None
    assert await client.get_collection(1) is None
    await client.close()


@pytest.mark.parametrize(
    ("status", "reason"),
    [
        (401, "TMDB rejected its token; check TMDB_READ_ACCESS_TOKEN"),
        (422, "TMDB returned HTTP 422"),
    ],
)
async def test_a_refusal_says_why(
    app_config: Settings, status: int, reason: str
) -> None:
    client, _transport = _client(
        app_config, {"/3/collection/1": httpx2.Response(status)}
    )

    with pytest.raises(UpstreamError, match=f"^{re.escape(reason)}$"):
        await client.get_collection(1)
    await client.close()


async def test_collection_lists_its_movies(app_config: Settings) -> None:
    client, _transport = _client(
        app_config,
        {
            "/3/collection/2344": httpx2.Response(
                200,
                json={
                    "id": 2344,
                    "name": "The Matrix Collection",
                    "poster_path": "/collection.jpg",
                    "parts": [
                        {"id": 624, "title": "The Matrix 5", "release_date": ""},
                        {
                            "id": 604,
                            "title": "The Matrix Reloaded",
                            "release_date": "2003-05-15",
                        },
                        {
                            "id": 603,
                            "title": "The Matrix",
                            "release_date": "1999-03-31",
                        },
                    ],
                },
            )
        },
    )

    collection = await client.get_collection(2344)
    await client.close()

    assert collection is not None
    assert collection.summary.poster_url == f"{IMAGE}/collection.jpg"
    # Oldest first, and one TMDB has not dated last.
    assert [part.tmdb_id for part in collection.parts] == [603, 604, 624]


async def test_collection_art_uses_collection_images_and_caches_by_language(
    app_config: Settings,
) -> None:
    client, transport = _client(
        app_config,
        {
            "/3/collection/10/images": httpx2.Response(
                200,
                json={
                    "posters": [
                        {"file_path": "/collection.jpg", "width": 1000, "height": 1500}
                    ],
                    "backdrops": [
                        {"file_path": "/background.jpg", "width": 1920, "height": 1080}
                    ],
                },
            )
        },
    )
    posters = await client.art_candidates(
        CatalogMediaType.COLLECTION, 10, ArtType.POSTER
    )
    backgrounds = await client.art_candidates(
        CatalogMediaType.COLLECTION, 10, ArtType.BACKGROUND
    )
    await client.close()
    assert [poster.url for poster in posters] == [f"{IMAGE}/collection.jpg"]
    assert [background.url for background in backgrounds] == [f"{IMAGE}/background.jpg"]
    assert transport.call_count == 1


async def test_public_lists_read_all_pages_filter_media_and_preserve_order(
    app_config: Settings,
) -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        assert request.url.host == "api.themoviedb.org"
        assert request.url.path == "/4/list/123"
        assert request.headers["Authorization"] == "Bearer test-key"
        page = request.url.params["page"]
        return httpx2.Response(
            200,
            json={
                "total_pages": 2,
                "results": [
                    {"id": 11, "media_type": "movie"},
                    {"id": 11, "media_type": "tv"},
                ]
                if page == "1"
                else [
                    {"id": 11, "media_type": "movie"},
                    {"id": 13, "media_type": "movie"},
                    {"id": 99, "media_type": "person"},
                    {"id": 14, "media_type": "tv"},
                ],
            },
        )

    factory, transport = mock_client_factory(handler)
    app_config.TMDB_READ_ACCESS_TOKEN = SecretStr("test-key")
    client = TMDBClient(
        app_config=app_config,
        client_factory=factory,
        limiter=RequestLimiter(min_interval=0),
    )
    try:
        assert await client.get_list_ids(123, MediaType.MOVIE) == (11, 13)
        assert await client.get_list_ids(123, MediaType.SHOW) == (11, 14)
        assert transport.call_count == 2
    finally:
        await client.close()


@pytest.mark.parametrize("answer", [{"results": []}, {"total_pages": 1}])
async def test_a_list_without_its_titles_or_length_is_unreadable_not_empty(
    app_config: Settings, answer: dict[str, object]
) -> None:
    client, _transport = _client(
        app_config, {"/4/list/123": httpx2.Response(200, json=answer)}
    )
    with pytest.raises(UpstreamError, match="unreadable"):
        await client.get_list_ids(123, MediaType.MOVIE)
    await client.close()


async def test_what_tmdb_leaves_empty_is_unknown(app_config: Settings) -> None:
    client, _transport = _client(
        app_config,
        {
            "/3/configuration/languages": httpx2.Response(200, json=[]),
            "/3/configuration/countries": httpx2.Response(
                200, json=[{"iso_3166_1": "SE", "english_name": "Sweden"}, {}]
            ),
            "/3/movie/1": httpx2.Response(
                200,
                json={
                    "id": 1,
                    "belongs_to_collection": None,
                    "external_ids": {"imdb_id": "", "tvdb_id": 0},
                    "networks": None,
                    "origin_country": ["SE"],
                    "original_language": "",
                    "vote_average": 0,
                    "vote_count": 0,
                },
            ),
        },
    )

    facts = await client.get_facts(MediaType.MOVIE, 1, "US")
    await client.close()

    assert facts is not None
    assert facts.origin_countries == ("Sweden",)
    assert (facts.rating, facts.votes, facts.networks, facts.streaming) == (
        None,
        0,
        (),
        (),
    )
    assert (facts.original_language, facts.collection_id) == (None, None)
    assert (facts.imdb_id, facts.tvdb_id) == (None, None)


async def test_missing_list_is_an_error_not_an_empty_membership(
    app_config: Settings,
) -> None:
    client, _transport = _client(app_config, {})
    try:
        with pytest.raises(NotFoundError):
            await client.get_list_ids(123, MediaType.MOVIE)
    finally:
        await client.close()


def _results(*results: dict[str, Any], **page: object) -> httpx2.Response:
    return httpx2.Response(200, json={"results": list(results), **page})


async def test_people_are_found_by_name_and_read_by_id(app_config: Settings) -> None:
    nolan = {
        "id": 525,
        "name": "Christopher Nolan",
        "known_for_department": "Directing",
        "profile_path": "/nolan.jpg",
        "biography": " Born in London. ",
    }
    client, _ = _client(
        app_config,
        {
            "/3/search/person": _results(nolan, {"id": 9, "name": "Extra"}),
            "/3/person/525": httpx2.Response(200, json=nolan),
        },
    )

    found, extra = await client.search_people("nolan")
    assert found == await client.get_person(525)
    assert await client.get_person(404) is None
    await client.close()

    assert found == TmdbPerson(
        tmdb_id=525,
        name="Christopher Nolan",
        known_for_department="Directing",
        profile_url=f"{IMAGE}/nolan.jpg",
        biography="Born in London.",
    )
    assert (extra.profile_url, extra.biography, extra.known_for_department) == (
        None,
        None,
        None,
    )


async def test_credits_are_read_by_role_oldest_first(app_config: Settings) -> None:
    client, transport = _client(
        app_config,
        {
            "/3/person/1/movie_credits": httpx2.Response(
                200,
                json={
                    "cast": [
                        {"id": 1, "character": "Hero", "release_date": "2010-01-01"},
                        {"id": 2, "character": "Self", "release_date": "2001-01-01"},
                        {"id": 3, "character": "Himself (archive footage)"},
                    ],
                    "crew": [
                        {"id": 4, "job": "Director", "release_date": "1999-01-01"},
                        {"id": 5, "department": "Writing", "job": "Novel"},
                        {"id": 6, "job": "Executive Producer"},
                        {"id": 7, "department": "Sound", "job": "Foley"},
                    ],
                },
            )
        },
    )

    async def credited(*roles: TmdbPersonRole) -> tuple[int, ...]:
        return await client.get_person_credits(1, MediaType.MOVIE, set(roles))

    assert await credited(TmdbPersonRole.ACTOR) == (1,)
    assert await credited(TmdbPersonRole.BIOGRAPHY) == (2, 3)
    assert await credited(TmdbPersonRole.DIRECTOR) == (4,)
    assert await credited(TmdbPersonRole.WRITER) == (5,)
    assert await credited(TmdbPersonRole.PRODUCER) == (6,)
    # A title is listed by its release, an undated one last.
    assert await credited(TmdbPersonRole.DIRECTOR, TmdbPersonRole.ACTOR) == (4, 1)
    assert await credited() == ()
    titles = await client.person_titles(1, MediaType.MOVIE)
    assert [title.tmdb_id for title in titles] == [1, 2, 4, 3, 5, 6, 7]
    with pytest.raises(NotFoundError):
        await client.get_person_credits(404, MediaType.SHOW, {TmdbPersonRole.ACTOR})
    await client.close()
    # One answer serves every role.
    assert transport.call_count == 2


async def test_companies_and_keywords_are_searched_read_and_listed(
    app_config: Settings,
) -> None:
    client, transport = _client(
        app_config,
        {
            "/3/search/keyword": _results({"id": 207317, "name": "christmas"}),
            "/3/company/41077": httpx2.Response(200, json={"id": 41077, "name": "A24"}),
            "/3/discover/movie": _results({"id": 1, "title": "Hereditary"}),
        },
    )

    assert await client.search_named(TmdbSearchBy.KEYWORD, "Christmas") == (
        TmdbNamed(207317, "christmas"),
    )
    assert await client.get_named(TmdbSearchBy.COMPANY, 41077) == TmdbNamed(
        41077, "A24"
    )
    assert await client.get_named(TmdbSearchBy.COMPANY, 1) is None
    parameters: dict[TmdbNamedKind, str] = {
        TmdbSearchBy.COMPANY: "with_companies",
        TmdbSearchBy.KEYWORD: "with_keywords",
    }
    for by, parameter in parameters.items():
        [title] = await client.discover(MediaType.MOVIE, by, 7)
        assert title.title == "Hereditary"
        assert transport.last_request.url.params[parameter] == "7"
    await client.close()


async def test_a_chart_is_read_page_by_page_up_to_the_limit(
    app_config: Settings,
) -> None:
    pages = {"1": [1, 2, 3], "2": [3, 4, 5], "3": [6]}

    def handler(request: httpx2.Request) -> httpx2.Response:
        ids = pages[request.url.params["page"]]
        return _results(*({"id": each} for each in ids), total_pages=3)

    factory, transport = mock_client_factory(handler)
    client = TMDBClient(
        app_config=app_config,
        client_factory=factory,
        limiter=RequestLimiter(min_interval=0),
    )

    async def chart(limit: int) -> tuple[int, ...]:
        return await client.get_chart_ids(
            MediaType.MOVIE, TmdbChart.POPULAR, limit, "SE"
        )

    # A title that moved between pages while they were read counts once.
    assert await chart(4) == (1, 2, 3, 4)
    assert transport.call_count == 2
    assert await chart(50) == (1, 2, 3, 4, 5, 6)
    await client.close()
    assert transport.call_count == 3
    assert transport.last_request.url.params["region"] == "SE"


async def test_a_lists_name_and_description_come_with_its_titles(
    app_config: Settings,
) -> None:
    client, transport = _client(
        app_config,
        {
            "/4/list/7": _results(
                {"id": 1, "media_type": "movie"},
                {"id": 2, "media_type": "tv"},
                total_pages=1,
                name="Favourites",
                description="",
            )
        },
    )

    assert await client.get_list_ids(7, MediaType.MOVIE) == (1,)
    assert await client.get_list_name(7) == "Favourites"
    assert await client.get_list_description(7) is None
    await client.close()
    assert transport.call_count == 1


async def test_a_failure_says_whether_tmdb_refused_or_never_answered(
    app_config: Settings,
) -> None:
    def offline(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("no route", request=request)

    garbled, _ = _client(
        app_config, {"/3/search/movie": httpx2.Response(200, text="<html>")}
    )
    factory, _ = mock_client_factory(offline)
    silent = TMDBClient(
        app_config=app_config,
        client_factory=factory,
        limiter=RequestLimiter(min_interval=0),
    )

    with pytest.raises(UpstreamError, match="unreadable"):
        await garbled.search("movie", "Matrix")
    with pytest.raises(UnavailableError, match="Could not reach TMDB"):
        await silent.search("movie", "Matrix")
    assert not await silent.test_connection()
    assert not await garbled.test_connection()
    reachable, _ = _client(
        app_config, {"/3/configuration": httpx2.Response(200, json={})}
    )
    assert await reachable.test_connection()
    for client in (garbled, silent, reachable):
        await client.close()


async def test_a_person_has_portraits_unless_tmdb_lacks_them(
    app_config: Settings,
) -> None:
    client, _transport = _client(
        app_config,
        {
            "/3/person/5/images": httpx2.Response(
                200,
                json={
                    "profiles": [
                        {"file_path": "/face.jpg", "width": 1000, "height": 1500}
                    ]
                },
            )
        },
    )

    assert [art.url for art in await client.person_portraits(5)] == [
        f"{IMAGE}/face.jpg"
    ]
    assert await client.person_portraits(6) == []
    assert await client.get_facts(MediaType.MOVIE, 6, "US") is None
    await client.close()


async def test_art_in_every_language_is_asked_for_without_a_filter(
    app_config: Settings,
) -> None:
    client, transport = _client(
        app_config, {"/3/movie/1/images": httpx2.Response(200, json={"posters": []})}
    )

    for language in TmdbLanguageFilter:
        await client.art_candidates(
            MediaType.MOVIE, 1, ArtType.POSTER, language_filter=language
        )
    await client.close()

    asked = {
        request.url.params.get("include_image_language")
        for request in transport.requests
    }
    assert asked == {None, "en,null"}


async def test_an_unnamed_role_is_still_a_credit(app_config: Settings) -> None:
    client, _transport = _client(
        app_config,
        {
            "/3/person/5/movie_credits": httpx2.Response(
                200,
                json={
                    "cast": [
                        {"id": 1, "release_date": "2001-01-01"},
                        {"id": 2, "character": "Self", "release_date": "2002-01-01"},
                    ],
                    "crew": [],
                },
            )
        },
    )

    found = await client.get_person_credits(
        5, MediaType.MOVIE, frozenset({TmdbPersonRole.ACTOR})
    )
    await client.close()

    assert found == (1,)
