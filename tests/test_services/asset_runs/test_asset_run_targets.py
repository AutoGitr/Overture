"""An Assets run's targets read the asset and check time of their own owner."""

lazy from dataclasses import replace
lazy from datetime import timedelta

lazy from overture.db.models.asset import Asset
lazy from overture.db.models.catalog import CatalogCollection
lazy from overture.db.models.media_item import MediaItem
lazy from overture.domain import MediaType, ServerAsset
lazy from overture.schemas.art import ArtMatchResponse
lazy from overture.services.asset_runs.plan import Target, not_needed
lazy from overture.services.asset_runs.sources import (
    REJECTED_CANDIDATES,
    no_match_reason,
)
lazy from overture.services.catalog.index import (
    NO_THEME,
    THEME_NOT_NEEDED,
    CatalogIndex,
)
lazy from overture.utils.time import utc_now
lazy from tests.helpers.collection_helpers import stored_collection
lazy from tests.helpers.factories import MediaItemFactory, SeasonFactory


def test_a_target_reads_the_asset_of_its_owner(
    media_item_factory: MediaItemFactory, season_factory: SeasonFactory
) -> None:
    item = media_item_factory(
        id=1,
        media_type=MediaType.SHOW,
        title="Show",
        art={
            "poster": {"url": "https://x/poster.jpg"},
            "background": {"url": "https://x/bg.jpg"},
        },
    )
    season = season_factory(
        season_num=2, art={"season_poster": {"url": "https://x/season.jpg"}}
    )

    poster = Target(item, ServerAsset.POSTER)
    season_poster = Target(season, ServerAsset.SEASON_POSTER, item)
    assert poster.asset.url == "https://x/poster.jpg"
    assert Target(item, ServerAsset.BACKGROUND).asset.url == "https://x/bg.jpg"
    assert season_poster.asset.url == "https://x/season.jpg"
    assert (poster.label, season_poster.label) == (
        "Show (poster)",
        "Show S02 (season_poster)",
    )
    saga = Target(stored_collection(title="Saga"), ServerAsset.THEME)
    assert saga.label == "Saga (collection theme)"


def test_a_season_poster_is_checked_when_its_season_was(
    media_item_factory: MediaItemFactory, season_factory: SeasonFactory
) -> None:
    item_checked = utc_now()
    season_checked = item_checked - timedelta(days=1)
    item = media_item_factory(id=1, last_matched_at=item_checked)
    season = season_factory(last_matched_at=season_checked)

    assert Target(item, ServerAsset.POSTER).last_checked == item_checked
    assert (
        Target(season, ServerAsset.SEASON_POSTER, item).last_checked == season_checked
    )


def test_what_needs_no_asset_says_why() -> None:
    movie = MediaItem(title="Movie", media_type=MediaType.MOVIE)
    saga = stored_collection(title="Saga", tmdb_collection_id=10)
    for owner, kind in (
        (movie, ServerAsset.THEME),
        (saga, ServerAsset.POSTER),
        (saga, ServerAsset.THEME),
    ):
        owner.assets.append(Asset(kind=kind, needed=False))

    def catalog(*, no_theme: bool) -> CatalogIndex:
        entry = CatalogCollection(tmdb_id=10, title="Saga", no_theme=no_theme)
        return replace(CatalogIndex.empty(), collections={10: entry})

    theme = Target(saga, ServerAsset.THEME)
    assert not_needed(Target(movie, ServerAsset.THEME), catalog(no_theme=True)) == (
        NO_THEME
    )
    assert not_needed(Target(saga, ServerAsset.POSTER), catalog(no_theme=True)) == (
        "collection settings need no poster"
    )
    assert not_needed(theme, catalog(no_theme=False)) == THEME_NOT_NEEDED
    assert not_needed(theme, catalog(no_theme=True)) == NO_THEME


def test_one_rejected_candidate_is_named_in_the_singular() -> None:
    assert no_match_reason(ArtMatchResponse(prefiltered=1), 5) == (
        f"1 candidate {REJECTED_CANDIDATES}"
    )
