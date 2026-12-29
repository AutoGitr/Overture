"""The library's filters, saved ones among them."""

lazy import pytest
lazy from pydantic import ValidationError

lazy from overture.collection_rules.fields import FIELDS
lazy from overture.db.models.media_item import MediaItem
lazy from overture.domain import (
    FilterField,
    FilterOperator,
    MediaType,
)
lazy from overture.schemas.criteria import (
    GROUP_CONDITIONS_MAX,
    FieldCondition,
    RadarrTagSource,
)
lazy from overture.schemas.library_filters import (
    LibraryFilterMatchRequest,
    SavedFilterWrite,
)
lazy from overture.services.collections.criteria import CriteriaContext, evaluate
lazy from overture.utils.errors import (
    ConflictError,
    InvalidRequestError,
    NotFoundError,
)
lazy from overture.utils.time import utc_now
lazy from tests.helpers.collection_fakes import (
    Manager,
    where,
)
lazy from tests.helpers.collection_helpers import library_rule, sources, titles
lazy from tests.helpers.collection_workflows import RefusedError, save
lazy from tests.helpers.term_helpers import holding


def test_tmdb_facts_are_tested_like_other_metadata() -> None:
    item = holding(
        MediaItem(
            media_type=MediaType.SHOW,
            title="Show",
            original_language="Japanese",
            tmdb_votes=500,
            last_aired=utc_now().date(),
        ),
        tmdb_keyword=["christmas"],
        streaming=["Netflix"],
    )
    context = CriteriaContext(sources={}, collections={}, now=utc_now())
    for tested, operator, value in (
        (FilterField.TMDB_KEYWORD, FilterOperator.IS, "Christmas"),
        (FilterField.ORIGINAL_LANGUAGE, FilterOperator.IS, "japanese"),
        (FilterField.TMDB_VOTES, FilterOperator.GTE, 100),
        (FilterField.LAST_AIRED, FilterOperator.IN_LAST, 7),
        (FilterField.STREAMING, FilterOperator.IS_NOT, "Hulu"),
    ):
        assert FIELDS[tested].tmdb
        criteria = where(tested, operator, value)
        assert evaluate([item], criteria, context) == [item], tested
    assert FIELDS[FilterField.VERSIONS].plex is None


async def test_a_library_filter_matches_each_condition_on_its_own(
    manager: Manager,
) -> None:
    filters = manager.service.library_filters
    first, second, manual = manager.ids
    action = FieldCondition(
        field=FilterField.GENRE, operator=FilterOperator.IS, value="Action"
    )
    named = FieldCondition(
        field=FilterField.TITLE, operator=FilterOperator.IS_NOT, value="Manual"
    )
    # The show holds it, in a library of another media type.
    animation = FieldCondition(
        field=FilterField.GENRE, operator=FilterOperator.IS, value="Animation"
    )

    matched = await filters.match(
        LibraryFilterMatchRequest(
            media_type=MediaType.MOVIE, conditions=[action, named, animation]
        )
    )

    assert matched.item_ids == [[first, second, manual], [first, second], []]
    unarted = FieldCondition(
        field=FilterField.ART_STATUS, operator=FilterOperator.IS, value="missing"
    )
    with pytest.raises(InvalidRequestError, match="tested in the browser"):
        await filters.match(
            LibraryFilterMatchRequest(media_type=MediaType.MOVIE, conditions=[unarted])
        )


async def test_library_status_fields_are_library_filters_only(manager: Manager) -> None:
    capabilities = manager.service.library_filters.capabilities(MediaType.MOVIE)
    offered = {entry.field: entry for entry in capabilities.fields}
    assert [choice.value for choice in offered[FilterField.ART_STATUS].choices] == [
        "complete",
        "partial",
        "missing",
    ]
    assert FilterField.OVERTUREDB_POSTER in offered
    # Movies have no seasons.
    assert FilterField.SEASON_POSTERS_STATUS not in offered
    collection_fields = manager.service.discovery.capabilities(MediaType.MOVIE).fields
    assert FilterField.ART_STATUS not in {entry.field for entry in collection_fields}
    with pytest.raises(RefusedError, match="not available"):
        await save(
            manager,
            library_rule(where(FilterField.ART_STATUS, FilterOperator.IS, "missing")),
            title="Unarted",
        )


async def test_saved_filters_are_kept_by_name_for_every_media_type_they_suit(
    manager: Manager,
) -> None:
    saved = manager.service.saved_filters
    horror = where(FilterField.GENRE, FilterOperator.IS, "Horror")

    created = await saved.create(
        SavedFilterWrite(
            name="  Late   night ", criteria=horror, media_type=MediaType.MOVIE
        )
    )
    assert (created.name, created.media_types) == (
        "Late night",
        [MediaType.MOVIE, MediaType.SHOW],
    )
    with pytest.raises(ConflictError, match="already named"):
        await saved.create(
            SavedFilterWrite(
                name="LATE NIGHT", criteria=horror, media_type=MediaType.SHOW
            )
        )
    # Only shows have seasons, so the filter is offered for shows alone.
    seasons = await saved.create(
        SavedFilterWrite(
            name="Seasons",
            media_type=MediaType.SHOW,
            criteria=where(
                FilterField.SEASON_POSTERS_STATUS, FilterOperator.IS, "missing"
            ),
        )
    )
    assert seasons.media_types == [MediaType.SHOW]
    assert seasons.unavailable == {
        MediaType.MOVIE: "Season posters status is not available for movies on Plex"
    }
    tagged = await saved.create(
        SavedFilterWrite(
            name="4K",
            media_type=MediaType.MOVIE,
            criteria=sources(RadarrTagSource(tags=["4k"])),
        )
    )
    assert tagged.media_types == [MediaType.MOVIE]
    assert "movies only" in tagged.unavailable[MediaType.SHOW]
    await saved.delete(tagged.id)

    renamed = await saved.update(
        created.id,
        SavedFilterWrite(name="Horror", criteria=horror, media_type=MediaType.SHOW),
    )
    assert [entry.name for entry in await saved.read_all()] == ["Horror", "Seasons"]
    assert renamed.criteria == horror

    # TMDB IDs name the titles of the media type the filter is made for.
    picks = await saved.create(
        SavedFilterWrite(
            name="Picks",
            media_type=MediaType.MOVIE,
            criteria=titles(1),
        )
    )
    assert (picks.media_type, picks.media_types) == (MediaType.MOVIE, [MediaType.MOVIE])
    assert picks.unavailable == {MediaType.SHOW: "Its TMDB IDs name movies"}
    assert renamed.media_type is None

    await saved.delete(created.id)
    assert [entry.name for entry in await saved.read_all()] == ["Picks", "Seasons"]
    with pytest.raises(NotFoundError, match="not found"):
        await saved.delete(created.id)


def test_a_library_filter_asks_no_more_than_one_group_of_conditions_holds() -> None:
    """It is tested as one group, so a longer list is refused as the request."""
    condition = FieldCondition(field=FilterField.HDR, value=False)
    LibraryFilterMatchRequest(
        media_type=MediaType.SHOW, conditions=[condition] * GROUP_CONDITIONS_MAX
    )
    with pytest.raises(ValidationError):
        LibraryFilterMatchRequest(
            media_type=MediaType.SHOW,
            conditions=[condition] * (GROUP_CONDITIONS_MAX + 1),
        )
