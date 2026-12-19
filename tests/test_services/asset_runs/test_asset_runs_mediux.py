"""An Assets run that asks Mediux takes one creator's art, and keeps it."""

lazy from collections import Counter
lazy from typing import override

lazy import pytest
lazy from sqlmodel.ext.asyncio.session import AsyncSession

lazy from overture.config import Settings
lazy from overture.db.models.media_item import MediaItem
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
lazy from overture.services.asset_runs.plan import AssetPlan, Target
lazy from overture.services.asset_runs.sources import Answer, ArtSources, BatchFacts
lazy from overture.services.catalog.index import CatalogIndex
lazy from overture.services.storage.assets import AssetStorage
lazy from tests.helpers.collection_helpers import stored_collection
lazy from tests.helpers.factories import MediaItemFactory, build, seed_asset
lazy from tests.helpers.mediux import FakeMediux, asset, image_url, set_row
lazy from tests.helpers.runtime_helpers import quiet_candidates, unused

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
