"""Criteria evaluation, member order, Plex queries and sets."""

lazy from collections import Counter
lazy from collections.abc import Sequence
lazy from datetime import UTC, date, datetime, timedelta
lazy from typing import Any, cast
lazy from zoneinfo import ZoneInfo

lazy import pytest
lazy from pydantic import ValidationError

lazy from overture.collection_rules.fields import (
    available_orders,
    dimension_available,
    field_available,
    field_label,
    field_operators,
    plex_tests,
)
lazy from overture.config import Settings
lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.session import Database
lazy from overture.domain import (
    CollectionOrder,
    FieldKind,
    FilterField,
    FilterOperator,
    MediaType,
    ServerType,
    SetDimension,
    SourceType,
    TermKind,
)
lazy from overture.integrations.mdblist import MDBListClient
lazy from overture.integrations.tmdb import TMDBClient
lazy from overture.repositories.collection_items import CollectionItem
lazy from overture.schemas.collections import (
    CollectionFieldRead,
    CollectionGeneratorBase,
    CustomSetValue,
)
lazy from overture.schemas.criteria import (
    FieldCondition,
    FilterGroup,
    MdblistSource,
    SourceCondition,
    TmdbCollectionSource,
)
lazy from overture.services.collections.criteria import (
    CriteriaContext,
    criteria_terms,
    evaluate,
    order_items,
)
lazy from overture.services.collections.sets import count_values, set_values
lazy from overture.services.collections.sources import SourceResolver
lazy from tests.helpers.collection_helpers import library_rule, on_field
lazy from tests.helpers.runtime_helpers import unused
lazy from tests.helpers.term_helpers import holding

NOW = datetime(2026, 10, 25, tzinfo=UTC)


def _item(item_id: int = 1, **kwargs: object) -> CollectionItem:
    values: dict[str, object] = {
        "id": item_id,
        "media_type": MediaType.MOVIE,
        "title": "Star Wars",
        "year": 1977,
        "release_date": date(1977, 5, 25),
        "critic_rating": 8.6,
        "duration_seconds": 121 * 60 + 59,
        "studio": "Lucasfilm",
        "content_rating": "PG",
        "resolution": "4k",
        "plays": 0,
        "unplayed": True,
        "server_added_at": datetime(2026, 10, 1, tzinfo=UTC),
        "tmdb_id": 11,
    }
    held: dict[str, Sequence[str]] = {
        "director": ["Irvin Kershner", "George Lucas"],
        "genre": ["Action", "Sci-Fi"],
        "actor": ["Mark Hamill"],
        "country": ["United States of America"],
        "label": ["Classic"],
    }
    for kind in TermKind:
        if kind in kwargs:
            held[kind] = cast("Sequence[str]", kwargs.pop(kind))
    values.update(kwargs)
    return holding(MediaItem(**values), **held)


def _context(
    sources: dict[str, frozenset[int]] | None = None,
    collections: dict[int, list[str]] | None = None,
) -> CriteriaContext:
    return CriteriaContext(
        sources=sources or {}, collections=collections or {}, now=NOW
    )


def _matches(
    item: CollectionItem,
    *conditions: FieldCondition,
    mode: str = "all",
    context: CriteriaContext | None = None,
) -> bool:
    group = FilterGroup.model_validate(
        {"mode": mode, "conditions": [c.model_dump() for c in conditions]}
    )
    return evaluate([item], group, context or _context()) == [item]


@pytest.mark.parametrize(
    ("condition", "expected"),
    [
        (on_field(FilterField.TITLE, FilterOperator.IS, "star wars"), True),
        (on_field(FilterField.TITLE, FilterOperator.IS_NOT, "Star Wars"), False),
        (on_field(FilterField.TITLE, FilterOperator.CONTAINS, "WARS"), True),
        (on_field(FilterField.TITLE, FilterOperator.DOES_NOT_CONTAIN, "trek"), True),
        (on_field(FilterField.TITLE, FilterOperator.STARTS_WITH, "star"), True),
        (on_field(FilterField.TITLE, FilterOperator.ENDS_WITH, "wars"), True),
        (on_field(FilterField.GENRE, FilterOperator.IS, "sci-fi"), True),
        (on_field(FilterField.GENRE, FilterOperator.IS_NOT, "Action"), False),
        (on_field(FilterField.DIRECTOR, FilterOperator.IS, "George Lucas"), True),
        (on_field(FilterField.DIRECTOR, FilterOperator.IS, "Irvin Kershner"), True),
        (on_field(FilterField.CONTENT_RATING, FilterOperator.IS, "PG-13"), False),
        (on_field(FilterField.YEAR, FilterOperator.GTE, 1977), True),
        (on_field(FilterField.YEAR, FilterOperator.GT, 1977), False),
        (on_field(FilterField.DECADE, FilterOperator.IS, 1970), True),
        (on_field(FilterField.CRITIC_RATING, FilterOperator.LT, 9), True),
        (on_field(FilterField.CRITIC_RATING, FilterOperator.IS_NOT, 5), True),
        (on_field(FilterField.AUDIENCE_RATING, FilterOperator.IS_NOT, 5), False),
        (on_field(FilterField.DURATION, FilterOperator.LTE, 120), False),
        (on_field(FilterField.DURATION, FilterOperator.IS, 121), True),
        (on_field(FilterField.ADDED, FilterOperator.IN_LAST, 30), True),
        (on_field(FilterField.ADDED, FilterOperator.NOT_IN_LAST, 30), False),
        (on_field(FilterField.RELEASED, FilterOperator.BEFORE, "1980-01-01"), True),
        (on_field(FilterField.RELEASED, FilterOperator.AFTER, "1977-05-25"), False),
        (on_field(FilterField.LAST_PLAYED, FilterOperator.IN_LAST, 30), False),
        (on_field(FilterField.LAST_PLAYED, FilterOperator.NOT_IN_LAST, 30), True),
        (on_field(FilterField.LAST_PLAYED, FilterOperator.BEFORE, "2000-01-01"), True),
        (on_field(FilterField.UNPLAYED, FilterOperator.IS, True), True),
        (on_field(FilterField.IN_PROGRESS, FilterOperator.IS_NOT, True), True),
        (on_field(FilterField.TMDB_ID, FilterOperator.IS, "11"), True),
        (on_field(FilterField.TMDB_ID, FilterOperator.IS_NOT, "11"), False),
    ],
)
def test_field_conditions_match_synced_metadata(
    condition: FieldCondition, expected: bool
) -> None:
    assert _matches(_item(), condition) is expected


def test_times_count_days_back_from_this_moment_as_plex_does() -> None:
    # Added a year and an hour ago: on the year's last day, but not within it.
    added = _item(server_added_at=NOW - timedelta(days=365, hours=1))
    assert not _matches(added, on_field(FilterField.ADDED, FilterOperator.IN_LAST, 365))
    assert _matches(added, on_field(FilterField.ADDED, FilterOperator.NOT_IN_LAST, 365))


def test_dates_are_the_apps_own_dates() -> None:
    # 23:30 UTC on 3 December is already 4 December in Stockholm.
    added = _item(server_added_at=datetime(2026, 12, 3, 23, 30, tzinfo=UTC))
    after = on_field(FilterField.ADDED, FilterOperator.AFTER, "2026-12-03")
    stockholm = CriteriaContext(
        sources={},
        collections={},
        now=datetime(2026, 12, 4, 12, tzinfo=ZoneInfo("Europe/Stockholm")),
    )
    assert _matches(added, after, context=stockholm)
    assert not _matches(added, after)


@pytest.mark.parametrize(
    ("condition", "expected"),
    [
        (on_field(FilterField.LAST_PLAYED, FilterOperator.NOT_IN_LAST, 30), True),
        (on_field(FilterField.LAST_PLAYED, FilterOperator.BEFORE, "2000-01-01"), True),
        (on_field(FilterField.LAST_PLAYED, FilterOperator.AFTER, "2000-01-01"), False),
    ],
)
def test_a_title_never_played_is_tested_west_of_utc(
    condition: FieldCondition, expected: bool
) -> None:
    new_york = CriteriaContext(
        sources={},
        collections={},
        now=datetime(2026, 12, 4, 12, tzinfo=ZoneInfo("America/New_York")),
    )
    never = _item(last_played_at=None)
    assert _matches(never, condition, context=new_york) is expected


def test_criteria_read_only_the_values_they_test() -> None:
    criteria = FilterGroup(
        conditions=[
            on_field(FilterField.ACTOR, FilterOperator.IS, "Mark Hamill"),
            on_field(FilterField.ACTOR, FilterOperator.IS_NOT, "Harrison Ford"),
            on_field(FilterField.YEAR, FilterOperator.GT, 1990),
        ],
        groups=[
            FilterGroup(
                conditions=[on_field(FilterField.GENRE, FilterOperator.IS, "Drama")]
            )
        ],
    )

    selection = criteria_terms([criteria], [TermKind.LABEL])

    assert selection.kinds == {TermKind.LABEL}
    assert selection.matching == {
        TermKind.ACTOR: {"mark hamill", "harrison ford"},
        TermKind.GENRE: {"drama"},
    }
    assert selection.read == {TermKind.ACTOR, TermKind.GENRE, TermKind.LABEL}


def test_groups_combine_conditions_sources_and_collections() -> None:
    first, second = _item(1), _item(2, title="Alien", genre=["Horror"], year=1979)
    franchise = SourceCondition(source=TmdbCollectionSource(collection_id=10))
    excluded = SourceCondition(
        operator=FilterOperator.IS_NOT, source=MdblistSource(identifiers=["a/b"])
    )
    criteria = FilterGroup(
        mode="any",
        conditions=[franchise],
        groups=[
            FilterGroup(
                conditions=[
                    on_field(FilterField.COLLECTION, FilterOperator.IS, "4"),
                    excluded,
                ]
            )
        ],
    )
    context = _context(
        sources={franchise.key: frozenset({1}), excluded.key: frozenset({1})},
        collections={2: ["4"]},
    )
    assert evaluate([first, second], criteria, context) == [first, second]
    assert criteria.source_conditions() == [franchise, excluded]
    assert evaluate([first], FilterGroup(), context) == []


def test_order_items_sorts_unknown_values_lowest_and_limits() -> None:
    items = [
        _item(1, title="B", critic_rating=7.0),
        _item(2, title="A", critic_rating=None),
        _item(3, title="C", critic_rating=9.0),
        _item(4, title="D", critic_rating=7.0),
    ]
    ordered = order_items(items, CollectionOrder.CRITIC_RATING_DESC)
    assert [item.id for item in ordered] == [3, 1, 4, 2]
    ascending = order_items(items, CollectionOrder.CRITIC_RATING_ASC, limit=2)
    assert [item.id for item in ascending] == [2, 1]
    custom = order_items(items, CollectionOrder.CUSTOM, source_order=[4, 2])
    assert [item.id for item in custom] == [4, 2, 1, 3]
    assert sorted(
        item.id or 0 for item in order_items(items, CollectionOrder.RANDOM)
    ) == [1, 2, 3, 4]
    released = order_items(
        [_item(1), _item(2, release_date=None, year=1970)], CollectionOrder.RELEASE_ASC
    )
    assert [item.id for item in released] == [2, 1]


def test_titles_sort_as_plex_sorts_them() -> None:
    titles = [
        "Zulu",
        "'71",
        "À Nous la Liberté",
        "3-Iron",
        "3 Women",
        "1",
        "The Godfather",
        "11.22.63",
        "9/11",
    ]
    items = [
        _item(
            index, title=title, sort_title="Godfather" if "Godfather" in title else None
        )
        for index, title in enumerate(titles)
    ]
    ordered = order_items(items, CollectionOrder.TITLE_ASC)
    assert [item.title for item in ordered] == [
        "1",
        "3 Women",
        "3-Iron",
        "9/11",
        "11.22.63",
        "'71",
        "À Nous la Liberté",
        "The Godfather",
        "Zulu",
    ]
    by_duration = order_items(
        [_item(1, duration_seconds=61), _item(2, title="A", duration_seconds=60)],
        CollectionOrder.DURATION_ASC,
    )
    assert [item.id for item in by_duration] == [2, 1]


@pytest.mark.parametrize(
    ("raw", "message"),
    [
        ({"field": "genre", "operator": "contains", "value": "a"}, "cannot use"),
        ({"field": "year", "operator": "is", "value": "abc"}, "Enter a number"),
        ({"field": "added", "operator": "in_last", "value": 0}, "whole number"),
        ({"field": "added", "operator": "before", "value": "01/02"}, "YYYY-MM-DD"),
        ({"field": "unplayed", "operator": "is", "value": "yes"}, "true or false"),
        ({"field": "genre", "operator": "is", "value": "  "}, "Enter a value"),
    ],
)
def test_field_conditions_validate_operator_and_value(
    raw: dict[str, object], message: str
) -> None:
    with pytest.raises(ValidationError, match=message):
        FieldCondition.model_validate(raw)


def test_field_conditions_normalise_values() -> None:
    assert on_field(FilterField.YEAR, FilterOperator.IS, "1990").value == 1990
    assert on_field(
        FilterField.CRITIC_RATING, FilterOperator.GTE, "7.5"
    ).value == pytest.approx(7.5)
    assert on_field(FilterField.ADDED, FilterOperator.IN_LAST, "30").value == 30
    assert (
        on_field(FilterField.RELEASED, FilterOperator.AFTER, " 2020-01-02 ").value
        == "2020-01-02"
    )


def test_rules_need_a_condition_and_a_plex_order_when_smart() -> None:
    criteria = FilterGroup(
        conditions=[on_field(FilterField.GENRE, FilterOperator.IS, "Action")]
    )
    with pytest.raises(ValidationError, match="at least one condition"):
        library_rule(criteria=FilterGroup())
    with pytest.raises(ValidationError, match="ordered by Plex"):
        library_rule(criteria=criteria, smart=True, order_type=CollectionOrder.CUSTOM)


@pytest.mark.parametrize(
    "field", [FilterField.HDR, FilterField.IN_PROGRESS, FilterField.RESOLUTION]
)
def test_plex_smart_collections_of_shows_cannot_negate_what_plex_tests_per_episode(
    field: FilterField,
) -> None:
    assert FilterOperator.IS_NOT not in field_operators(field, smart=MediaType.SHOW)
    assert FilterOperator.IS_NOT in field_operators(field, smart=None)
    assert (FilterOperator.IS_NOT in field_operators(field, smart=MediaType.MOVIE)) is (
        field is not FilterField.RESOLUTION
    )
    assert FilterOperator.IS_NOT in field_operators(
        FilterField.DOLBY_VISION, smart=MediaType.SHOW
    )


def test_a_tmdb_fact_is_tested_through_a_label_even_where_plex_names_it() -> None:
    assert not plex_tests(FilterField.NETWORK, MediaType.SHOW)


def test_fields_adapt_to_the_server_and_evaluation() -> None:
    assert field_available(
        FilterField.UNPLAYED, ServerType.PLEX, MediaType.MOVIE, smart=False
    )
    assert not field_available(
        FilterField.UNPLAYED, ServerType.JELLYFIN, MediaType.MOVIE, smart=False
    )
    assert field_available(
        FilterField.AUDIO_LANGUAGE, ServerType.PLEX, MediaType.MOVIE, smart=False
    )
    assert field_available(
        FilterField.AUDIO_LANGUAGE, ServerType.JELLYFIN, MediaType.SHOW, smart=False
    )
    assert not field_available(
        FilterField.AGE_RATING, ServerType.PLEX, MediaType.MOVIE, smart=False
    )
    assert field_available(
        FilterField.AGE_RATING, ServerType.PLEX, MediaType.MOVIE, smart=True
    )
    assert not field_available(
        FilterField.TITLE, ServerType.EMBY, MediaType.MOVIE, smart=True
    )
    assert not field_available(
        FilterField.DIRECTOR, ServerType.PLEX, MediaType.SHOW, smart=False
    )
    assert field_label(FilterField.LABEL, ServerType.JELLYFIN) == "Tag"
    assert field_label(FilterField.LABEL, ServerType.PLEX) == "Label"
    assert available_orders(ServerType.JELLYFIN, MediaType.MOVIE, smart=False) == [
        CollectionOrder.RELEASE_ASC,
        CollectionOrder.TITLE_ASC,
    ]
    plex_regular = available_orders(ServerType.PLEX, MediaType.MOVIE, smart=False)
    assert CollectionOrder.CUSTOM in plex_regular
    assert CollectionOrder.PLAYS_DESC in plex_regular
    assert CollectionOrder.CUSTOM not in available_orders(
        ServerType.PLEX, MediaType.MOVIE, smart=True
    )
    assert not dimension_available(
        SetDimension.FRANCHISE, ServerType.PLEX, MediaType.SHOW
    )


def test_sets_count_filter_rank_and_title_values() -> None:
    items = [
        _item(1, year=1977, genre=["Action", "Sci-Fi"]),
        _item(2, year=1979, genre=["Horror", "Sci-Fi"], unplayed=False),
        _item(3, year=1994, genre=["Drama"], tmdb_collection_id=10),
        _item(4, year=None, genre=[], tmdb_collection_id=10),
    ]
    decades = CollectionGeneratorBase(
        dimension=SetDimension.DECADE, title_format="{value}s"
    )
    counts = count_values(decades, MediaType.MOVIE, items, _context())
    assert counts == Counter({"1970": 2, "1990": 1})
    values = set_values(decades, MediaType.MOVIE, counts, {})
    assert [(value.title, value.count) for value in values] == [
        ("1970s", 2),
        ("1990s", 1),
    ]
    assert values[0].criteria.conditions == [
        on_field(FilterField.DECADE, FilterOperator.IS, 1970)
    ]

    unplayed = FilterGroup(
        conditions=[on_field(FilterField.UNPLAYED, FilterOperator.IS, True)]
    )
    genres = CollectionGeneratorBase(
        dimension=SetDimension.GENRE,
        criteria=unplayed,
        exclude=["drama"],
        top=1,
        title_format="Unwatched {value}",
    )
    counts = count_values(genres, MediaType.MOVIE, items, _context())
    values = set_values(genres, MediaType.MOVIE, counts, {})
    assert [value.title for value in values] == ["Unwatched Action"]
    assert values[0].criteria.groups == [unplayed]

    franchises = CollectionGeneratorBase(
        dimension=SetDimension.FRANCHISE,
        strip_prefix="The ",
        strip_suffix=" Collection",
        include=["the matrix collection"],
    )
    counts = count_values(franchises, MediaType.MOVIE, items, _context())
    values = set_values(
        franchises, MediaType.MOVIE, counts, {"10": "The Matrix Collection"}
    )
    assert [(value.value, value.title) for value in values] == [("10", "Matrix")]
    assert values[0].criteria.source_conditions() == [
        SourceCondition(source=TmdbCollectionSource(collection_id=10))
    ]


def test_a_custom_value_makes_collections_only_of_the_media_types_it_names() -> None:
    items = [_item(1, year=1977, genre=["Sci-Fi"]), _item(2, year=1994, genre=[])]
    sci_fi = FilterGroup(
        conditions=[on_field(FilterField.GENRE, FilterOperator.IS, "Sci-Fi")]
    )
    universes = CollectionGeneratorBase(
        dimension=SetDimension.CUSTOM,
        custom_values=[
            CustomSetValue(
                name="Both", criteria={MediaType.MOVIE: sci_fi, MediaType.SHOW: sci_fi}
            ),
            CustomSetValue(name="Shows", criteria={MediaType.SHOW: sci_fi}),
        ],
    )

    movies = count_values(universes, MediaType.MOVIE, items, _context())

    assert movies == Counter({"Both": 1})
    [value] = set_values(universes, MediaType.MOVIE, movies, {})
    assert (value.title, value.criteria) == ("Both", sci_fi)
    with pytest.raises(ValidationError, match="Add a condition to Empty"):
        CustomSetValue(name="Empty", criteria={MediaType.MOVIE: FilterGroup()})


def test_set_titles_need_the_value() -> None:
    with pytest.raises(ValidationError, match=r"\{value\}"):
        CollectionGeneratorBase(dimension=SetDimension.GENRE, title_format="Genre")
    with pytest.raises(ValidationError, match=r"\{value\}"):
        CollectionGeneratorBase(
            dimension=SetDimension.GENRE, title_format="{value} {title}"
        )


def test_tmdb_title_list_source_available_without_tmdb_key(
    app_config: Settings,
) -> None:
    resolver = SourceResolver(
        database=unused(Database),
        app_config=app_config,
        tmdb=unused(TMDBClient),
        mdblist=unused(MDBListClient),
    )
    assert resolver.unavailable(SourceType.TMDB_ITEM, MediaType.MOVIE) is None
    assert (
        resolver.unavailable(SourceType.TMDB_LIST, MediaType.MOVIE)
        == "Set TMDB_READ_ACCESS_TOKEN to use TMDB"
    )


@pytest.mark.parametrize(
    ("field", "asked"),
    [
        (FilterField.TITLE, "STAR WARS"),
        (FilterField.STUDIO, "lucasfilm"),
        (FilterField.GENRE, "sci-fi"),
        (FilterField.COUNTRY, "united states of america"),
    ],
)
def test_the_contract_says_which_fields_match_ignoring_case(
    field: FilterField, asked: str
) -> None:
    """The editor reads ``ignores_case`` to list a value as the one it matches."""
    read = CollectionFieldRead.of(field, ServerType.PLEX, media_type=MediaType.MOVIE)
    assert read.ignores_case is True
    assert _matches(_item(), on_field(field, FilterOperator.IS, asked))


def test_only_text_and_tag_fields_match_ignoring_case() -> None:
    assert {kind for kind in FieldKind if kind.ignores_case} == {
        FieldKind.TEXT,
        FieldKind.TAG,
    }


#: A film whose file says all there is to say, and a show whose files say less.
UHD = {
    "hdr": True,
    "dolby_vision": True,
    "hdr10_plus": False,
    "atmos": True,
    "file_size_bytes": 12_900_000_000,
    "bitrate_kbps": 24_500,
    "audio_language": ["English", "French"],
    "subtitle_language": ["English", "Spanish"],
    "video_codec": ["HEVC"],
    "audio_codec": ["TrueHD"],
    "subtitle_codec": ["PGS"],
    "audio_layout": ["7.1"],
}
SDR = {"media_type": MediaType.SHOW, "hdr": False, "hdr10_plus": True}


@pytest.mark.parametrize(
    ("streams", "condition", "expected"),
    [
        (UHD, on_field(FilterField.HDR, FilterOperator.IS, True), True),
        (UHD, on_field(FilterField.DOLBY_VISION, FilterOperator.IS, True), True),
        (UHD, on_field(FilterField.HDR10_PLUS, FilterOperator.IS, False), True),
        (UHD, on_field(FilterField.ATMOS, FilterOperator.IS, True), True),
        (UHD, on_field(FilterField.FILE_SIZE, FilterOperator.IS, 12), True),
        (UHD, on_field(FilterField.BITRATE, FilterOperator.GTE, 24), True),
        (UHD, on_field(FilterField.AUDIO_LANGUAGE, FilterOperator.IS, "french"), True),
        (
            UHD,
            on_field(FilterField.SUBTITLE_LANGUAGE, FilterOperator.IS, "spanish"),
            True,
        ),
        (UHD, on_field(FilterField.VIDEO_CODEC, FilterOperator.IS, "hevc"), True),
        (UHD, on_field(FilterField.AUDIO_CODEC, FilterOperator.IS, "truehd"), True),
        (UHD, on_field(FilterField.SUBTITLE_CODEC, FilterOperator.IS, "pgs"), True),
        (UHD, on_field(FilterField.AUDIO_LAYOUT, FilterOperator.IS, "7.1"), True),
        (SDR, on_field(FilterField.HDR, FilterOperator.IS, True), False),
        (SDR, on_field(FilterField.HDR10_PLUS, FilterOperator.IS, True), True),
        (SDR, on_field(FilterField.AUDIO_LANGUAGE, FilterOperator.IS, "french"), False),
        (SDR, on_field(FilterField.FILE_SIZE, FilterOperator.GTE, 0), False),
    ],
)
def test_conditions_test_what_a_titles_files_hold(
    streams: dict[str, Any], condition: FieldCondition, expected: bool
) -> None:
    assert _matches(_item(**streams), condition) is expected


def test_an_unknown_date_matches_no_date_condition() -> None:
    item = _item(release_date=None)

    assert not _matches(
        item, on_field(FilterField.RELEASED, FilterOperator.BEFORE, "2030-01-01")
    )
