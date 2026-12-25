"""An Assets run that asks Mediux takes one creator's art, and keeps it."""

lazy from collections import Counter
lazy from typing import Any, override

lazy import pytest
lazy from sqlmodel.ext.asyncio.session import AsyncSession

lazy from overture.config import Settings
lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.models.season import Season
lazy from overture.db.models.settings import AppSettings
lazy from overture.db.session import Database
lazy from overture.domain import (
    CURRENT_SELECTION,
    DEFAULT_ART_SOURCE_ORDER,
    ArtRunSource,
    ArtSourceStep,
    ArtType,
    CatalogMediaType,
    CollectionPosterStyle,
    MediaType,
    ServerAsset,
)
lazy from overture.schemas.asset_runs import ArtRunRequest
lazy from overture.services.art.candidates import CandidatePolicy
lazy from overture.services.art.collection_art import CollectionArtService
lazy from overture.services.art.matcher import ArtMatcher, ImageComparison
lazy from overture.services.asset_runs import run as asset_run
lazy from overture.services.asset_runs.plan import AssetPlan, Target
lazy from overture.services.asset_runs.sources import Answer, ArtSources, BatchFacts
lazy from overture.services.catalog.index import CatalogIndex
lazy from overture.services.downloads.queue import JobTarget
lazy from overture.services.storage.assets import AssetStorage
lazy from tests.helpers.asset_run_helpers import (
    Context,
    art_matcher,
    as_job_context,
    make_run_downloads,
    progress_logs,
)
lazy from tests.helpers.collection_helpers import stored_collection
lazy from tests.helpers.factories import (
    MediaItemFactory,
    SeasonFactory,
    build,
    seed_asset,
)
lazy from tests.helpers.mediux import (
    FakeMediux,
    asset,
    image,
    image_id,
    image_url,
    set_row,
    set_title,
)
lazy from tests.helpers.runtime_helpers import (
    make_local_assets,
    quiet_candidates,
    unused,
)

ABOVE: list[ArtSourceStep] = [ArtRunSource.MEDIUX, CURRENT_SELECTION]
BELOW: list[ArtSourceStep] = [CURRENT_SELECTION, ArtRunSource.MEDIUX]


def _mediux() -> FakeMediux:
    """A movie with two posters, the second of the more downloaded Set."""
    return FakeMediux(
        {
            "/movies/tmdb/603": "/movies/603",
            "/movies/603": {"collection": None},
            "/movies/603/assets": {
                "posters": [
                    asset(1, in_set=("movieSet", 1)),
                    asset(2, in_set=("movieSet", 2), creator="willtong93"),
                ],
                "backdrops": [],
            },
            "/movies/603/sets": [set_row(1, downloads=1), set_row(2, downloads=9)],
            "/collections/tmdb/10": "/collections/10",
            "/collections/10/assets": {"posters": [asset(3)], "backdrops": []},
            "/collections/10/sets": [],
        }
    )


class Comparing(ArtMatcher):
    def __init__(self, compared: ImageComparison) -> None:
        self.compared = compared

    @override
    async def compare(
        self, url: str, *, fingerprint: str | None, content_hash: str | None
    ) -> ImageComparison:
        return self.compared


class NothingInPlace(CollectionArtService):
    def __init__(self) -> None:
        """Hold no image for any collection."""

    @override
    async def in_place(self, row: object, art_type: ArtType) -> None:
        return None


def _sources(
    fake: FakeMediux,
    order: list[ArtSourceStep],
    *,
    app_config: Settings,
    database: Database,
    matcher: ArtMatcher | None = None,
) -> ArtSources:
    return ArtSources(
        ArtRunRequest(source_order=order),
        matcher=matcher or unused(ArtMatcher),
        collection_art=NothingInPlace(),
        candidates=quiet_candidates(
            app_config=app_config, database=database, mediux=fake.client
        ),
        asset_storage=AssetStorage(app_config=app_config),
        database=database,
    )


async def _ask(
    sources: ArtSources, target: Target, *, settings: AppSettings | None = None
) -> Answer:
    facts = BatchFacts(
        CatalogIndex.empty(), CandidatePolicy.of(settings or AppSettings())
    )
    return await sources.ask(target, facts, [ArtRunSource.MEDIUX])


def _movie(**fields: object) -> MediaItem:
    return build(
        MediaItem,
        id=1,
        media_type=MediaType.MOVIE,
        title="The Matrix",
        tmdb_id=603,
        **fields,
    )


def test_mediux_is_asked_only_when_a_run_names_it() -> None:
    assert ArtRunSource.MEDIUX not in DEFAULT_ART_SOURCE_ORDER
    assert not ArtRunSource.MEDIUX.catalog


async def test_an_empty_slot_takes_the_most_downloaded_sets_art(
    app_config: Settings, database: Database
) -> None:
    sources = _sources(_mediux(), BELOW, app_config=app_config, database=database)
    answer = await _ask(sources, Target(_movie(), ServerAsset.POSTER))
    assert answer.decision is not None
    assert answer.decision.value == image_url(2)
    assert answer.decision.reason == "Mediux poster by willtong93; 1000x1500"
    assert answer.decision.poster_style is None


async def test_art_saved_from_mediux_stays_while_mediux_has_it(
    app_config: Settings, database: Database
) -> None:
    fake = _mediux()
    sources = _sources(fake, ABOVE, app_config=app_config, database=database)
    movie = _movie()
    seed_asset(movie, ServerAsset.POSTER, url=image_url(1))
    target = Target(movie, ServerAsset.POSTER)
    kept = await _ask(sources, target)
    assert kept.decision is not None
    assert kept.decision.value == image_url(1)

    seed_asset(movie, ServerAsset.POSTER, url=image_url(7))
    replaced = await _ask(sources, target)
    assert replaced.decision is not None
    assert replaced.decision.value == image_url(2)


@pytest.mark.parametrize(
    ("compared", "reason"),
    [
        (
            ImageComparison(distance=0, identical=True),
            "Mediux artwork is identical to the local file",
        ),
        (
            ImageComparison(distance=30, identical=False),
            "Mediux artwork is a different picture, d=30",
        ),
    ],
)
async def test_mediux_below_current_selection_never_replaces_a_local_file(
    compared: ImageComparison, reason: str, app_config: Settings, database: Database
) -> None:
    sources = _sources(
        _mediux(),
        BELOW,
        app_config=app_config,
        database=database,
        matcher=Comparing(compared),
    )
    movie = _movie()
    seed_asset(movie, ServerAsset.POSTER, file_hash="hash", fingerprint="a" * 64)
    answer = await _ask(sources, Target(movie, ServerAsset.POSTER))
    if compared.identical:
        assert answer.decision is not None
        assert answer.decision.reason == reason
        assert answer.decision.adopt is not None
    else:
        assert answer.decision is None
        assert answer.notes.declined == [reason]


async def test_a_slot_mediux_cannot_fill_says_why(
    app_config: Settings, database: Database
) -> None:
    sources = _sources(_mediux(), BELOW, app_config=app_config, database=database)
    movie = Target(_movie(), ServerAsset.BACKGROUND)
    assert (await _ask(sources, movie)).notes.empty == ["Mediux: no background"]
    off = await _ask(sources, movie, settings=AppSettings(mediux_art=False))
    assert off.notes.empty == ["Mediux: turned off in Settings"]
    unknown = stored_collection(
        id=1, server_item_id="c", media_type=MediaType.MOVIE, title="Mine"
    )
    assert (await _ask(sources, Target(unknown, ServerAsset.POSTER))).notes.empty == [
        "Mediux: the collection has no TMDB collection ID"
    ]


async def test_a_collections_poster_is_saved_as_its_own(
    app_config: Settings, database: Database
) -> None:
    sources = _sources(_mediux(), BELOW, app_config=app_config, database=database)
    row = stored_collection(
        id=1,
        server_item_id="c",
        media_type=MediaType.MOVIE,
        title="Saga",
        tmdb_collection_id=10,
    )
    answer = await _ask(sources, Target(row, ServerAsset.POSTER))
    assert answer.decision is not None
    assert answer.decision.value == image_url(3)
    assert answer.decision.poster_style is CollectionPosterStyle.INDIVIDUAL


#: The seasons each Set of :func:`_show_mediux` has a poster for, its most
#: downloaded Set first. A poster's number is its Set, then its season.
SHOW_SETS = {1: (1, 2, 3, 4), 2: (1, 2, 3), 3: (1, 2, 4)}


def _show_mediux() -> FakeMediux:
    """A show whose Sets each hold its poster, as season 0, and some seasons'."""
    data: dict[str, Any] = {
        "/shows/tmdb/70523": "/shows/70523",
        "/shows/70523": {
            "seasons": [{"id": 80 + n, "seasonNumber": n} for n in (1, 2, 3, 4)]
        },
        "/shows/70523/sets": [
            set_row(number, downloads=9 - number) for number in SHOW_SETS
        ],
    }
    for number in (1, 2, 3, 4):
        data[f"/seasons/{80 + number}/assets"] = {
            "posters": [
                asset(10 * held + number, in_set=("showSet", held))
                for held, seasons in SHOW_SETS.items()
                if number in seasons
            ],
            "backdrops": [],
        }
    for held, seasons in SHOW_SETS.items():
        data[f"/show-set/{held}"] = set_row(
            held,
            show=set_title(
                70523,
                poster=image(10 * held),
                seasons=[
                    {"seasonNumber": n, "poster": image(10 * held + n)} for n in seasons
                ],
            ),
        )
        for number in (0, *seasons):
            data[f"/assets/{image_id(10 * held + number)}"] = asset(
                10 * held + number, in_set=("showSet", held)
            )
    return FakeMediux(data)


@pytest.mark.parametrize(
    ("poster", "seasons", "filled", "taken"),
    [
        pytest.param(None, {}, 3, 13, id="nothing saved: the most downloaded"),
        pytest.param(20, {}, 3, 23, id="the show's poster names the Set"),
        pytest.param(20, {1: 11, 2: 32}, 4, 34, id="the nearest season comes first"),
        pytest.param(
            10, {1: 11, 2: 22}, 4, 14, id="a Set without the season is passed"
        ),
        pytest.param(None, {1: 21, 2: 22}, 4, 14, id="no Set of the show's has it"),
        pytest.param(None, {2: 99, 1: 21}, 3, 23, id="an image Mediux lost is passed"),
        pytest.param(20, {3: 13}, 3, 13, id="the season's own art stays"),
    ],
)
async def test_a_season_takes_its_poster_from_a_set_its_show_uses(
    poster: int | None,
    seasons: dict[int, int],
    filled: int,
    taken: int,
    app_config: Settings,
    database: Database,
) -> None:
    show = build(
        MediaItem, id=1, media_type=MediaType.SHOW, title="Dark", tmdb_id=70523
    )
    if poster is not None:
        seed_asset(show, ServerAsset.POSTER, url=image_url(poster))
    seed_asset(show, ServerAsset.BACKGROUND, url="https://image.tmdb.org/t/p/x/1.jpg")
    rows = {n: build(Season, id=n, media_item_id=1, season_num=n) for n in (1, 2, 3, 4)}
    for number, saved in seasons.items():
        seed_asset(rows[number], ServerAsset.SEASON_POSTER, url=image_url(saved))
    fake = _show_mediux()
    sources = _sources(fake, ABOVE, app_config=app_config, database=database)
    answer = await sources.ask(
        Target(rows[filled], ServerAsset.SEASON_POSTER, show),
        BatchFacts(
            CatalogIndex.empty(),
            CandidatePolicy.of(AppSettings()),
            seasons={1: list(rows.values())},
        ),
        [ArtRunSource.MEDIUX],
    )
    assert answer.decision is not None
    assert answer.decision.value == image_url(taken)
    # Mediux is asked only about its own images, and once about each Set.
    asked = {path: n for path, n in fake.asked.items() if path.startswith("/assets/")}
    own = {
        f"/assets/{image_id(saved)}" for saved in (poster, *seasons.values()) if saved
    }
    assert asked.keys() <= own
    assert set(asked.values()) <= {1}
    if seasons == {1: 21, 2: 22}:
        assert asked == {f"/assets/{image_id(22)}": 1}


async def test_a_run_gives_a_new_season_the_set_of_the_season_before_it(
    db_session: AsyncSession,
    media_item_factory: MediaItemFactory,
    season_factory: SeasonFactory,
    monkeypatch: pytest.MonkeyPatch,
    app_config: Settings,
    database: Database,
) -> None:
    db_session.add(
        media_item_factory(media_type=MediaType.SHOW, title="Dark", tmdb_id=70523)
    )
    for number, saved in ((1, image_url(21)), (2, None)):
        art = {"season_poster": {"url": saved}} if saved else None
        db_session.add(
            season_factory(art, id=number, season_num=number, episode_count=8)
        )
    await db_session.commit()
    queued: dict[int | None, str | None] = {}

    async def queue(target: JobTarget, **_kwargs: Any) -> bool:
        queued[target.season_id] = target.target_url
        return True

    monkeypatch.setattr(asset_run, "queue_download", queue)
    context = Context(database)
    await asset_run.run_art(
        as_job_context(context),
        ArtRunRequest(source_order=BELOW, art_types=[ArtType.SEASON_POSTER]),
        **make_run_downloads(app_config=app_config, database=database),
        art_matcher=art_matcher(app_config=app_config, database=database),
        art=unused(CollectionArtService),
        candidates=quiet_candidates(
            app_config=app_config, database=database, mediux=_show_mediux().client
        ),
        local_assets=make_local_assets(app_config=app_config, database=database),
        app_config=app_config,
        database=database,
    )
    assert queued[2] == image_url(22), progress_logs(context)


async def test_a_large_run_first_reads_which_titles_have_art(
    db_session: AsyncSession,
    media_item_factory: MediaItemFactory,
    app_config: Settings,
    database: Database,
) -> None:
    plan = AssetPlan()
    plan.visit(media_item_factory(id=1), [(ServerAsset.POSTER, None)])
    plan.visit(
        stored_collection(id=1, server_item_id="c", media_type=MediaType.MOVIE),
        [(ServerAsset.POSTER, None)],
    )
    assert plan.visited == Counter(
        {CatalogMediaType.MOVIE: 1, CatalogMediaType.COLLECTION: 1}
    )

    visited = {CatalogMediaType.MOVIE: 500}
    asked: list[Counter[str]] = []
    without: list[ArtSourceStep] = [CURRENT_SELECTION, ArtRunSource.OVERTUREDB]
    for order in (BELOW, without):
        fake = FakeMediux({"/movies": []})
        sources = _sources(fake, order, app_config=app_config, database=database)
        await sources.prepare(visited)
        asked.append(fake.asked)
    assert asked == [{"/movies": 1}, {}]

    db_session.add(AppSettings(mediux_art=False))
    await db_session.commit()
    fake = FakeMediux({"/movies": []})
    await _sources(fake, BELOW, app_config=app_config, database=database).prepare(
        visited
    )
    assert fake.asked == {}
