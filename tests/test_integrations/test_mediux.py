"""Mediux is read as its API asks, and its art offered as Overture takes it."""

lazy import asyncio
lazy from time import monotonic
lazy from typing import Any, get_args

lazy import httpx2
lazy import pytest
lazy from pydantic import BaseModel

lazy from overture.domain import ArtLanguageFilter, ArtSource, ArtType, CatalogMediaType
lazy from overture.integrations import mediux, mediux_wire
lazy from overture.integrations.mediux import MediuxClient, MediuxTitle
lazy from overture.utils import rate_limit
lazy from overture.utils.errors import UnavailableError, UpstreamError
lazy from tests.helpers.http_mock import RecordingMockTransport
lazy from tests.helpers.mediux import (
    FakeMediux,
    asset,
    image,
    image_id,
    image_url,
    set_row,
    set_title,
)
lazy from tests.helpers.provider_specs import ProviderSpec

MATRIX = MediuxTitle(
    CatalogMediaType.MOVIE, "The Matrix", 1999, tmdb_id=603, imdb_id="tt0133093"
)
DARK = MediuxTitle(CatalogMediaType.SHOW, "Dark", 2017, tmdb_id=None, tvdb_id=334824)
SAGA = MediuxTitle(CatalogMediaType.COLLECTION, "Saga", None, tmdb_id=10)

#: Each answer Overture reads, by the path it comes from.
ANSWERS: dict[str, type[BaseModel]] = {
    "/movies/{id}/assets": mediux_wire.MediuxAssets,
    "/shows/{id}/assets": mediux_wire.MediuxAssets,
    "/collections/{id}/assets": mediux_wire.MediuxAssets,
    "/seasons/{id}/assets": mediux_wire.MediuxAssets,
    "/assets/{id}": mediux_wire.AssetRecord,
    "/movies/{id}": mediux_wire.MovieDetails,
    "/shows/{id}": mediux_wire.ShowDetails,
    "/movies/{id}/sets": mediux_wire.SetRecord,
    "/shows/{id}/sets": mediux_wire.SetRecord,
    "/collections/{id}/sets": mediux_wire.SetRecord,
    "/movie-set/{id}": mediux_wire.MovieSet,
    "/show-set/{id}": mediux_wire.ShowSet,
    "/collection-set/{id}": mediux_wire.CollectionSet,
    "/movies": mediux_wire.IndexPart,
    "/shows": mediux_wire.IndexPart,
    "/collections": mediux_wire.IndexPart,
    "/movies/chunks/{chunk}": mediux_wire.IndexEntry,
    "/shows/chunks/{chunk}": mediux_wire.IndexEntry,
    "/collections/chunks/{chunk}": mediux_wire.IndexEntry,
}


def _art(*posters: dict[str, Any], backdrops: tuple[dict[str, Any], ...] = ()) -> Any:
    return {"posters": list(posters), "backdrops": list(backdrops)}


async def _posters(
    fake: FakeMediux, title: MediuxTitle = MATRIX, **options: Any
) -> list[str]:
    options.setdefault("language_filter", ArtLanguageFilter.EN_NULL)
    found = await fake.client.art_candidates(title, ArtType.POSTER, **options)
    return [candidate.url for candidate in found]


def _check_described(
    spec: ProviderSpec, model: type[BaseModel], schema: dict[str, Any], where: str
) -> None:
    """Every field *model* reads is one *schema* requires, null only if it says so."""
    schema = spec.resolve(schema)
    branches = [spec.resolve(branch) for branch in schema.get("anyOf", [schema])]
    [schema] = [branch for branch in branches if branch.get("type") != "null"]
    if schema["type"] == "array":
        _check_described(spec, model, schema["items"], where)
        return
    for name, field in model.model_fields.items():
        key = field.alias or name
        assert key in schema["required"], f"{where}.{key}"
        described = spec.resolve(schema["properties"][key])
        options = described.get("anyOf", [described])
        nullable = any("null" in (option.get("type") or "") for option in options)
        taken = get_args(field.annotation) or (field.annotation,)
        assert nullable == (type(None) in taken), f"{where}.{key}"
        for option in taken:
            if isinstance(option, type) and issubclass(option, BaseModel):
                _check_described(
                    spec, option, schema["properties"][key], f"{where}.{key}"
                )


@pytest.mark.parametrize("path", ANSWERS)
def test_every_field_read_is_one_mediux_describes(path: str) -> None:
    spec = ProviderSpec("mediux")
    answer = spec.document["paths"][path]["get"]["responses"]["200"]
    envelope = spec.resolve(answer["content"]["application/json"]["schema"])
    _check_described(spec, ANSWERS[path], envelope["properties"]["data"], path)


async def test_a_titles_art_is_offered_with_who_made_it() -> None:
    fake = FakeMediux(
        {
            "/movies/tmdb/603": "/movies/900",
            "/movies/900/assets": _art(
                asset(1, creator="willtong93", language="xx"),
                backdrops=(asset(2, size=(3840, 2160)),),
            ),
            "/movies/900/sets": [],
            "/movies/900": {"collection": None},
        }
    )
    [poster] = await fake.client.art_candidates(
        MATRIX, ArtType.POSTER, language_filter=ArtLanguageFilter.EN_NULL
    )
    assert (poster.url, poster.source, poster.creator) == (
        image_url(1),
        ArtSource.MEDIUX,
        "willtong93",
    )
    assert poster.preview_url == f"https://img.mediux.io/assets/w300/{image_id(1)}.avif"
    assert (poster.width, poster.height, poster.iso_639_1) == (1000, 1500, None)
    [background] = await fake.client.art_candidates(
        MATRIX, ArtType.BACKGROUND, language_filter=ArtLanguageFilter.EN_NULL
    )
    assert (background.url, background.iso_639_1) == (image_url(2), "en")
    # The second slot is answered from the first's reads, and says who asks.
    assert set(fake.asked.values()) == {1}
    assert {r.headers["User-Agent"] for r in fake.requests} == {"Overture/1.2.3"}
    assert {r.url.host for r in fake.requests} == {"api.mediux.io"}
    await fake.client.close()


async def test_the_most_downloaded_sets_come_first_collection_sets_included() -> None:
    fake = FakeMediux(
        {
            "/movies/tmdb/603": "/movies/603/",
            "/movies/603/assets": _art(
                asset(1),
                asset(2, in_set=("movieSet", 20)),
                asset(3, in_set=("collectionSet", 30)),
                asset(4, in_set=("movieSet", 20), size=(2000, 3000)),
                asset(5, in_set=("movieSet", 99)),
                asset(6, in_set=("collectionSet", 40)),
            ),
            "/movies/603/sets": [set_row(20, downloads=5)],
            "/movies/603": {"collection": {"id": 2344}},
            "/collections/2344/sets": [
                set_row(30, downloads=70),
                set_row(40, downloads=90, language="de"),
            ],
        }
    )
    assert await _posters(fake) == [image_url(n) for n in (6, 3, 4, 2, 1, 5)]
    offered = await fake.client.art_candidates(
        MATRIX, ArtType.POSTER, language_filter=ArtLanguageFilter.EN_NULL
    )
    # One of a Set made in another language is not found through the Sets.
    assert [art.in_set for art in offered] == [False, True, True, True, False, False]
    listed = await fake.client.sets(MATRIX, ArtLanguageFilter.EN_NULL)
    assert [(found.record.id, found.collection) for found in listed] == [
        (30, True),
        (20, False),
    ]

    unranked = FakeMediux(
        {key: fake.data[key] for key in ("/movies/tmdb/603", "/movies/603/assets")}
    )
    assert await _posters(unranked, ranked=False) == [
        image_url(n) for n in (1, 2, 3, 4, 5, 6)
    ]
    assert len(unranked.requests) == 2


async def test_other_languages_and_unusable_images_are_left_out() -> None:
    fake = FakeMediux(
        {
            "/collections/tmdb/10": "/collections/10",
            "/collections/10/assets": _art(
                asset(1, language="de"),
                asset(2, language=None),
                asset(3, extension="webp"),
            ),
            "/collections/10/sets": [
                set_row(1, language="de"),
                set_row(2, language="xx"),
            ],
        }
    )
    assert await _posters(fake, SAGA) == [image_url(2)]
    assert await _posters(fake, SAGA, language_filter=ArtLanguageFilter.ALL) == [
        image_url(1),
        image_url(2),
    ]
    listed = await fake.client.sets(SAGA, ArtLanguageFilter.EN_NULL)
    assert [(found.record.id, found.collection) for found in listed] == [(2, True)]


async def test_a_season_is_found_by_its_number() -> None:
    fake = FakeMediux(
        {
            "/shows/tvdb/334824": "/shows/70523",
            "/shows/70523": {"seasons": [{"id": 8, "seasonNumber": 1}]},
            "/shows/70523/sets": [],
            "/seasons/8/assets": _art(asset(1)),
        }
    )
    options: dict[str, Any] = {"language_filter": ArtLanguageFilter.EN_NULL}
    read = fake.client.art_candidates
    [found] = await read(DARK, ArtType.SEASON_POSTER, season_num=1, **options)
    assert found.url == image_url(1)
    assert await read(DARK, ArtType.SEASON_POSTER, season_num=2, **options) == []
    del fake.data["/seasons/8/assets"]
    gone = FakeMediux({k: v for k, v in fake.data.items() if "season" not in k})
    gone.data["/shows/tvdb/334824"] = "/shows/70523"
    assert (
        await gone.client.art_candidates(
            DARK, ArtType.SEASON_POSTER, season_num=1, **options
        )
        == []
    )


async def test_a_title_is_tried_under_each_id_and_an_unknown_one_remembered() -> None:
    fake = FakeMediux({"/movies/imdb/tt0133093": "/movies/603"})
    assert await fake.client.find(MATRIX) == 603
    assert list(fake.asked) == ["/movies/tmdb/603", "/movies/imdb/tt0133093"]
    assert await _posters(fake) == []

    unknown = FakeMediux()
    assert await _posters(unknown, SAGA) == []
    assert await unknown.client.sets(SAGA, ArtLanguageFilter.ALL) == []
    assert unknown.asked == {"/collections/tmdb/10": 1}


async def test_a_lookup_that_names_no_title_is_an_error() -> None:
    fake = FakeMediux({"/collections/tmdb/10": "/elsewhere"})
    with pytest.raises(UpstreamError, match="without naming a title"):
        await fake.client.find(SAGA)


@pytest.mark.parametrize(
    ("kind", "key", "extra"),
    [
        (CatalogMediaType.MOVIE, "movie", {}),
        (CatalogMediaType.SHOW, "show", {"seasons": []}),
        (CatalogMediaType.COLLECTION, "collection", {"movies": []}),
    ],
)
async def test_a_sets_contents_are_read_by_its_kind(
    kind: CatalogMediaType, key: str, extra: dict[str, Any]
) -> None:
    fake = FakeMediux({f"/{kind}-set/5": {**set_row(5), key: set_title(9, **extra)}})
    found = await fake.client.set_contents(5, kind)
    assert found is not None
    assert getattr(found, key).id == 9
    assert await fake.client.set_contents(6, kind) is None


async def test_a_shows_set_is_found_by_any_image_in_it() -> None:
    fake = FakeMediux(
        {
            f"/assets/{image_id(1)}": asset(1, in_set=("showSet", 5)),
            f"/assets/{image_id(2)}": asset(2),
            f"/assets/{image_id(3)}": asset(3, in_set=("collectionSet", 5)),
            f"/assets/{image_id(4)}": asset(4, in_set=("showSet", 6)),
            "/show-set/5": set_row(
                5,
                show=set_title(
                    9,
                    poster=image(10),
                    seasons=[
                        {"seasonNumber": 1, "poster": image(1, extension="png")},
                        {"seasonNumber": 2, "poster": None},
                    ],
                ),
            ),
        }
    )
    held = await fake.client.show_set_links(image_url(1))
    assert held == {image_url(10), image_url(1).replace(".jpg", ".png")}
    # In no Set, in one of a collection, in a Set that is gone, and gone itself.
    for number in (2, 3, 4, 7):
        assert await fake.client.show_set_links(image_url(number)) == frozenset()


async def test_an_answer_is_confirmed_by_its_etag_once_it_is_stale() -> None:
    sent: list[str | None] = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        sent.append(request.headers.get("If-None-Match"))
        if sent[-1] == '"a"':
            return httpx2.Response(304)
        return httpx2.Response(
            200,
            json={"data": set_row(5, movie=set_title(9))},
            headers={"ETag": '"a"'},
        )

    transport = RecordingMockTransport(handle)
    client = MediuxClient(app_version="1", transport=transport, fresh_seconds=0)
    first = await client.set_contents(5, CatalogMediaType.MOVIE)
    assert first is not None
    assert await client.set_contents(5, CatalogMediaType.MOVIE) == first
    assert sent == [None, '"a"']


async def test_requests_stop_while_mediux_limits_them(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = 1000.0
    monkeypatch.setattr(rate_limit, "monotonic", lambda: now)
    fake = FakeMediux({"/movies/tmdb/603": 429})
    with pytest.raises(UnavailableError, match="try again in 600s"):
        await fake.client.find(MATRIX)
    with pytest.raises(UnavailableError, match="limiting requests"):
        await fake.client.find(SAGA)
    assert len(fake.requests) == 1

    now += 601
    fake.data["/collections/tmdb/10"] = "/collections/10"
    assert await fake.client.find(SAGA) == 10


async def test_a_named_wait_and_an_outage_pause_requests_too() -> None:
    named = FakeMediux(
        {"/movies/tmdb/603": httpx2.Response(429, headers={"Retry-After": "700"})}
    )
    with pytest.raises(UnavailableError, match="try again in 700s"):
        await named.client.find(MATRIX)
    down = FakeMediux(
        {"/movies/tmdb/603": httpx2.Response(503, headers={"Retry-After": "90"})}
    )
    with pytest.raises(UnavailableError, match="unavailable; try again in 90s"):
        await down.client.find(MATRIX)


async def test_refusals_and_unreadable_answers_are_named() -> None:
    fake = FakeMediux(
        {
            "/movies/tmdb/603": 400,
            "/movie-set/1": {"id": 1},
            "/movie-set/2": 410,
        }
    )
    with pytest.raises(UpstreamError, match="HTTP 400"):
        await fake.client.find(MATRIX)
    with pytest.raises(UpstreamError, match="cannot read"):
        await fake.client.set_contents(1, CatalogMediaType.MOVIE)
    assert await fake.client.set_contents(2, CatalogMediaType.MOVIE) is None

    def fail(_request: httpx2.Request) -> httpx2.Response:
        raise httpx2.TooManyRedirects("broken")

    transport = RecordingMockTransport(fail)
    client = MediuxClient(app_version="1", transport=transport)
    with pytest.raises(UnavailableError, match="could not be reached"):
        await client.find(MATRIX)


def _index(*parts: tuple[int, str]) -> list[dict[str, str]]:
    return [{"path": f"/movies/chunks/{n}", "updatedAt": at} for n, at in parts]


async def test_an_index_answers_for_titles_without_art(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = 1000.0
    monkeypatch.setattr(mediux, "monotonic", lambda: now)
    fake = FakeMediux(
        {
            "/movies": _index((0, "a"), (1, "a"), (2, "a")),
            "/movies/chunks/0": [{"id": 603, "title": "The Matrix", "year": 1999}],
            "/movies/chunks/1": [{"id": 10001, "title": "Renamed", "year": 2001}],
            "/movies/tmdb/5": "/movies/10001",
        },
        fresh_seconds=0,
    )
    load = fake.client.load_index
    await load(CatalogMediaType.MOVIE, 3)
    assert fake.asked == {"/movies": 1}, "asking about three titles is less work"

    await asyncio.gather(*(load(CatalogMediaType.MOVIE, 4) for _ in range(2)))
    assert fake.asked.total() == 5
    movie = CatalogMediaType.MOVIE
    assert await fake.client.find(MediuxTitle(movie, "Other", 1999, tmdb_id=7)) is None
    assert fake.asked.total() == 5
    # A name and year count too: Mediux does not promise its IDs are TMDB's.
    assert await fake.client.find(MediuxTitle(movie, "renamed", 2001, tmdb_id=5)) == (
        10001
    )
    assert await fake.client.find(MATRIX) is None, "listed, so it was asked about"
    assert fake.asked["/movies/tmdb/603"] == 1
    await fake.client.find(MediuxTitle(movie, "Other", 1, tmdb_id=None, imdb_id="tt1"))
    assert fake.asked["/movies/imdb/tt1"] == 1

    # An hour on the index is read again, but only the parts that changed.
    now += 3601
    fake.data["/movies"] = _index((0, "a"), (1, "b"), (2, "a"))
    fake.data["/movies/chunks/1"] = [{"id": 7, "title": "Other", "year": 1999}]
    await load(movie, 4)
    assert fake.asked["/movies/chunks/0"] == 1
    assert fake.asked["/movies/chunks/1"] == 2


async def test_a_family_without_an_index_is_asked_title_by_title() -> None:
    fake = FakeMediux({"/movies/tmdb/603": "/movies/603"})
    await fake.client.load_index(CatalogMediaType.MOVIE, 1000)
    assert await fake.client.find(MATRIX) == 603


async def test_requests_are_spaced_apart() -> None:
    sent: list[float] = []

    def answer(_request: httpx2.Request) -> httpx2.Response:
        sent.append(monotonic())
        return httpx2.Response(404)

    transport = RecordingMockTransport(answer)
    client = MediuxClient(app_version="1.2.3", transport=transport, spacing=0.05)

    await asyncio.gather(client.show_set_links("1"), client.show_set_links("2"))

    first, second = sent
    assert second - first >= 0.04
