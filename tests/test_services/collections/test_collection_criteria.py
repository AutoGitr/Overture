"""Criteria evaluation, member order, Plex queries and sets."""

lazy from collections import Counter
lazy from collections.abc import Sequence
lazy from datetime import UTC, date, datetime, timedelta
lazy from typing import cast
lazy from zoneinfo import ZoneInfo

lazy import pytest
lazy from pydantic import ValidationError

lazy from overture.collection_rules.fields import (
    DIMENSIONS,
    available_orders,
    dimension_available,
    field_available,
    field_label,
    field_operators,
    labelled_field,
)
lazy from overture.config import Settings
lazy from overture.db.models.media_item import MediaItem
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
lazy from overture.media_servers.plex.query import (
    choice_keys,
    compile_plex_query,
    tag_keys,
)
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
lazy from overture.services.collections.sources import SourceResolver, condition_label
lazy from tests.helpers.collection_helpers import library_rule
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


def _field(
    field: FilterField, operator: FilterOperator, value: str | float | bool
) -> FieldCondition:
    return FieldCondition(field=field, operator=operator, value=value)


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
        (_field(FilterField.TITLE, FilterOperator.IS, "star wars"), True),
        (_field(FilterField.TITLE, FilterOperator.IS_NOT, "Star Wars"), False),
        (_field(FilterField.TITLE, FilterOperator.CONTAINS, "WARS"), True),
        (_field(FilterField.TITLE, FilterOperator.DOES_NOT_CONTAIN, "trek"), True),
        (_field(FilterField.TITLE, FilterOperator.STARTS_WITH, "star"), True),
        (_field(FilterField.TITLE, FilterOperator.ENDS_WITH, "wars"), True),
        (_field(FilterField.GENRE, FilterOperator.IS, "sci-fi"), True),
        (_field(FilterField.GENRE, FilterOperator.IS_NOT, "Action"), False),
        (_field(FilterField.DIRECTOR, FilterOperator.IS, "George Lucas"), True),
        (_field(FilterField.DIRECTOR, FilterOperator.IS, "Irvin Kershner"), True),
        (_field(FilterField.CONTENT_RATING, FilterOperator.IS, "PG-13"), False),
        (_field(FilterField.YEAR, FilterOperator.GTE, 1977), True),
        (_field(FilterField.YEAR, FilterOperator.GT, 1977), False),
        (_field(FilterField.DECADE, FilterOperator.IS, 1970), True),
        (_field(FilterField.CRITIC_RATING, FilterOperator.LT, 9), True),
        (_field(FilterField.CRITIC_RATING, FilterOperator.IS_NOT, 5), True),
        (_field(FilterField.AUDIENCE_RATING, FilterOperator.IS_NOT, 5), False),
        (_field(FilterField.DURATION, FilterOperator.LTE, 120), False),
        (_field(FilterField.DURATION, FilterOperator.IS, 121), True),
        (_field(FilterField.ADDED, FilterOperator.IN_LAST, 30), True),
        (_field(FilterField.ADDED, FilterOperator.NOT_IN_LAST, 30), False),
        (_field(FilterField.RELEASED, FilterOperator.BEFORE, "1980-01-01"), True),
        (_field(FilterField.RELEASED, FilterOperator.AFTER, "1977-05-25"), False),
        (_field(FilterField.LAST_PLAYED, FilterOperator.IN_LAST, 30), False),
        (_field(FilterField.LAST_PLAYED, FilterOperator.NOT_IN_LAST, 30), True),
        (_field(FilterField.LAST_PLAYED, FilterOperator.BEFORE, "2000-01-01"), True),
        (_field(FilterField.UNPLAYED, FilterOperator.IS, True), True),
        (_field(FilterField.IN_PROGRESS, FilterOperator.IS_NOT, True), True),
        (_field(FilterField.TMDB_ID, FilterOperator.IS, "11"), True),
        (_field(FilterField.TMDB_ID, FilterOperator.IS_NOT, "11"), False),
    ],
)
def test_field_conditions_match_synced_metadata(
    condition: FieldCondition, expected: bool
) -> None:
    assert _matches(_item(), condition) is expected


def test_times_count_days_back_from_this_moment_as_plex_does() -> None:
    # Added a year and an hour ago: on the year's last day, but not within it.
    added = _item(server_added_at=NOW - timedelta(days=365, hours=1))
    assert not _matches(added, _field(FilterField.ADDED, FilterOperator.IN_LAST, 365))
    assert _matches(added, _field(FilterField.ADDED, FilterOperator.NOT_IN_LAST, 365))


def test_dates_are_the_apps_own_dates() -> None:
    # 23:30 UTC on 3 December is already 4 December in Stockholm.
    added = _item(server_added_at=datetime(2026, 12, 3, 23, 30, tzinfo=UTC))
    after = _field(FilterField.ADDED, FilterOperator.AFTER, "2026-12-03")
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
        (_field(FilterField.LAST_PLAYED, FilterOperator.NOT_IN_LAST, 30), True),
        (_field(FilterField.LAST_PLAYED, FilterOperator.BEFORE, "2000-01-01"), True),
        (_field(FilterField.LAST_PLAYED, FilterOperator.AFTER, "2000-01-01"), False),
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
            _field(FilterField.ACTOR, FilterOperator.IS, "Mark Hamill"),
            _field(FilterField.ACTOR, FilterOperator.IS_NOT, "Harrison Ford"),
            _field(FilterField.YEAR, FilterOperator.GT, 1990),
        ],
        groups=[
            FilterGroup(
                conditions=[_field(FilterField.GENRE, FilterOperator.IS, "Drama")]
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
                    _field(FilterField.COLLECTION, FilterOperator.IS, "4"),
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
    assert _field(FilterField.YEAR, FilterOperator.IS, "1990").value == 1990
    assert _field(
        FilterField.CRITIC_RATING, FilterOperator.GTE, "7.5"
    ).value == pytest.approx(7.5)
    assert _field(FilterField.ADDED, FilterOperator.IN_LAST, "30").value == 30
    assert (
        _field(FilterField.RELEASED, FilterOperator.AFTER, " 2020-01-02 ").value
        == "2020-01-02"
    )


def test_rules_need_a_condition_and_a_plex_order_when_smart() -> None:
    criteria = FilterGroup(
        conditions=[_field(FilterField.GENRE, FilterOperator.IS, "Action")]
    )
    with pytest.raises(ValidationError, match="at least one condition"):
        library_rule(criteria=FilterGroup())
    with pytest.raises(ValidationError, match="ordered by Plex"):
        library_rule(criteria=criteria, smart=True, order_type=CollectionOrder.CUSTOM)


def test_plex_query_uses_documented_operators_and_tag_keys() -> None:
    criteria = FilterGroup(
        conditions=[
            _field(FilterField.TITLE, FilterOperator.IS, "12 Angry Men"),
            _field(FilterField.STUDIO, FilterOperator.DOES_NOT_CONTAIN, "Fox"),
            _field(FilterField.GENRE, FilterOperator.IS, "action"),
            _field(FilterField.COUNTRY, FilterOperator.IS_NOT, "Atlantis"),
            _field(FilterField.YEAR, FilterOperator.GTE, 1990),
            _field(FilterField.USER_RATING, FilterOperator.LTE, 7),
            _field(FilterField.DURATION, FilterOperator.LT, 60),
            _field(FilterField.ADDED, FilterOperator.IN_LAST, 30),
            _field(FilterField.RELEASED, FilterOperator.BEFORE, "2000-01-01"),
            _field(FilterField.UNPLAYED, FilterOperator.IS_NOT, True),
        ]
    )
    query = compile_plex_query(
        criteria,
        media_type=MediaType.MOVIE,
        order=CollectionOrder.CRITIC_RATING_DESC,
        limit=50,
        choices={"genre": choice_keys([("12", "Action")])},
        labels={},
    )
    # The operator's "=" is encoded: Plex reads a bare "title==X" as
    # "title contains =X". ">=" and "<=" are Plex's inclusive bounds.
    assert query.split("&") == [
        "sort=rating%3Adesc",
        "limit=50",
        "title%3D=12%20Angry%20Men",
        "and=1",
        "studio%21=Fox",
        "and=1",
        "genre=12",
        "and=1",
        "country%21=-1",
        "and=1",
        "year%3E=1990",
        "and=1",
        "userRating%3C=7",
        "and=1",
        "duration%3C%3C=3600000",
        "and=1",
        "addedAt%3E%3E=-30d",
        "and=1",
        "originallyAvailableAt%3C%3C=946684800",
        "and=1",
        "unwatched=0",
    ]


def test_plex_query_names_a_collection_by_its_id_before_another_ones_index() -> None:
    # Plex lists collections as (index, Overture ID); collection 812 has index
    # 40, and another collection has index 812.
    choices = {"collection": choice_keys([("40", "812"), ("812", "5")])}
    criteria = FilterGroup(
        conditions=[_field(FilterField.COLLECTION, FilterOperator.IS, "812")]
    )
    query = compile_plex_query(
        criteria,
        media_type=MediaType.MOVIE,
        order=CollectionOrder.TITLE_ASC,
        limit=None,
        choices=choices,
        labels={},
    )
    assert "collection=40" in query.split("&")


def test_plex_query_works_around_what_plex_ignores_and_names_show_fields() -> None:
    criteria = FilterGroup(
        conditions=[
            _field(FilterField.DECADE, FilterOperator.IS_NOT, 1990),
            _field(FilterField.AUDIO_LANGUAGE, FilterOperator.IS_NOT, "English"),
            _field(FilterField.AUDIO_LANGUAGE, FilterOperator.IS, "english"),
            _field(FilterField.UNPLAYED, FilterOperator.IS, True),
        ]
    )
    query = compile_plex_query(
        criteria,
        media_type=MediaType.SHOW,
        order=CollectionOrder.TITLE_ASC,
        limit=None,
        choices={
            "episode.audioLanguage": choice_keys(
                [("en", "English"), ("en-US", "English"), ("sv", "Svenska")]
            )
        },
        labels={},
    )
    # Plex ignores "decade!=", lists English under two keys and tests a show's
    # audio on its episodes and its unplayed episodes as "unwatchedLeaves".
    assert query.split("&") == [
        "sort=titleSort",
        "push=1",
        "year%3C%3C=1990",
        "or=1",
        "year%3E%3E=1999",
        "pop=1",
        "and=1",
        "push=1",
        "episode.audioLanguage%21=en",
        "and=1",
        "episode.audioLanguage%21=en-US",
        "pop=1",
        "and=1",
        "episode.audioLanguage=en%2Cen-US",
        "and=1",
        "unwatchedLeaves=1",
    ]


def test_plex_query_matches_text_with_an_apostrophe_by_its_start_and_end() -> None:
    title = "'Allo 'Allo!"
    query = compile_plex_query(
        FilterGroup(
            conditions=[
                _field(FilterField.TITLE, FilterOperator.IS, title),
                _field(FilterField.TITLE, FilterOperator.IS_NOT, title),
            ]
        ),
        media_type=MediaType.SHOW,
        order=CollectionOrder.TITLE_ASC,
        limit=None,
        choices={},
        labels={},
    )
    # Plex fails "title==" and "title!==" on an apostrophe.
    value = "%27Allo%20%27Allo%21"
    assert query.split("&") == [
        "sort=titleSort",
        "push=1",
        f"title%3C={value}",
        "and=1",
        f"title%3E={value}",
        "pop=1",
        "and=1",
        f"title%21={value}",
    ]


def test_plex_query_nests_groups_and_filters_sources_by_label() -> None:
    source = SourceCondition(source=MdblistSource(identifiers=["user/list"]))
    criteria = FilterGroup(
        mode="any",
        conditions=[source],
        groups=[
            FilterGroup(
                conditions=[
                    _field(FilterField.LABEL, FilterOperator.IS, "Kids"),
                    _field(FilterField.HDR, FilterOperator.IS, True),
                ]
            ),
            FilterGroup(),
        ],
    )
    assert tag_keys(criteria, MediaType.MOVIE, {source.key: "overture:x"}) == {"label"}
    query = compile_plex_query(
        criteria,
        media_type=MediaType.MOVIE,
        order=CollectionOrder.RANDOM,
        limit=None,
        choices={"label": choice_keys([("7", "overture:x"), ("8", "Kids")])},
        labels={source.key: "overture:x"},
    )
    assert query == "sort=random&label=7&or=1&push=1&label=8&and=1&hdr=1&pop=1"


def test_plex_tests_fields_it_lacks_through_overture_labels() -> None:
    language = _field(FilterField.ORIGINAL_LANGUAGE, FilterOperator.IS, "ja")
    criteria = FilterGroup(
        conditions=[language, _field(FilterField.GENRE, FilterOperator.IS, "Drama")]
    )
    label = condition_label(language)
    assert label == "overture:field:original_language:is:ja"
    assert tag_keys(criteria, MediaType.MOVIE, {language.key: label}) == {
        "genre",
        "label",
    }
    query = compile_plex_query(
        criteria,
        media_type=MediaType.MOVIE,
        order=CollectionOrder.TITLE_ASC,
        limit=None,
        choices={
            "label": choice_keys([("9", label)]),
            "genre": choice_keys([("4", "Drama")]),
        },
        labels={language.key: label},
    )
    assert query == "sort=titleSort&label=9&and=1&genre=4"


def test_plex_show_queries_test_media_fields_on_episodes() -> None:
    criteria = FilterGroup(
        conditions=[
            _field(FilterField.RESOLUTION, FilterOperator.IS, "4K"),
            _field(FilterField.DOLBY_VISION, FilterOperator.IS, True),
            _field(FilterField.HDR10_PLUS, FilterOperator.IS_NOT, True),
            _field(FilterField.AGE_RATING, FilterOperator.LT, 13),
        ]
    )
    assert tag_keys(criteria, MediaType.SHOW, {}) == {"episode.resolution"}
    query = compile_plex_query(
        criteria,
        media_type=MediaType.SHOW,
        order=CollectionOrder.TITLE_ASC,
        limit=None,
        choices={"episode.resolution": choice_keys([("4k", "4K")])},
        labels={},
    )
    assert query.split("&") == [
        "sort=titleSort",
        "episode.resolution=4k",
        "and=1",
        "episode.dovi=1",
        "and=1",
        # "=0" would match a show by any one episode without HDR10+.
        "episode.hdr10plus%21=1",
        "and=1",
        "contentRatingAge%3C%3C=13",
    ]
    assert field_available(
        FilterField.RESOLUTION, ServerType.PLEX, MediaType.SHOW, smart=True
    )
    # Sync reads each show's episode resolutions, so every server's collections
    # test them.
    assert all(
        field_available(FilterField.RESOLUTION, server, MediaType.SHOW, smart=False)
        for server in ServerType
    )
    assert not field_available(
        FilterField.EDITION, ServerType.PLEX, MediaType.SHOW, smart=True
    )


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


def test_plex_tests_show_episodes_files_and_subtitles_in_its_own_units() -> None:
    shows = compile_plex_query(
        FilterGroup(
            conditions=[
                _field(FilterField.EPISODE_ADDED, FilterOperator.IN_LAST, 14),
                _field(FilterField.EPISODE_LAST_PLAYED, FilterOperator.IN_LAST, 30),
                _field(FilterField.FILE_SIZE, FilterOperator.GT, 2),
            ]
        ),
        media_type=MediaType.SHOW,
        order=CollectionOrder.EPISODE_ADDED_DESC,
        limit=None,
        choices={},
        labels={},
    )
    # Plex counts sizes in bytes; more than 2 GB starts at 3 whole gigabytes.
    assert shows.split("&") == [
        "sort=episode.addedAt%3Adesc",
        "episode.addedAt%3E%3E=-14d",
        "and=1",
        "episode.lastViewedAt%3E%3E=-30d",
        "and=1",
        "episode.mediaSize%3E=3000000000",
    ]
    movies = compile_plex_query(
        FilterGroup(
            conditions=[
                _field(FilterField.BITRATE, FilterOperator.GTE, 20),
                _field(FilterField.SUBTITLE_CODEC, FilterOperator.IS, "SRT"),
            ]
        ),
        media_type=MediaType.MOVIE,
        order=CollectionOrder.TITLE_ASC,
        limit=None,
        choices={"subtitleCodec": choice_keys([("srt", "SRT")])},
        labels={},
    )
    assert movies.split("&") == [
        "sort=titleSort",
        "mediaBitrate%3E=20000000",
        "and=1",
        "subtitleCodec=srt",
    ]
    # Plex alone tests them, and orders shows by their episodes.
    assert not field_available(
        FilterField.EPISODE_ADDED, ServerType.PLEX, MediaType.SHOW, smart=False
    )
    assert not field_available(
        FilterField.EPISODE_ADDED, ServerType.PLEX, MediaType.MOVIE, smart=True
    )
    shows_smart = available_orders(ServerType.PLEX, MediaType.SHOW, smart=True)
    assert {
        CollectionOrder.EPISODE_ADDED_DESC,
        CollectionOrder.UNPLAYED_EPISODES_ASC,
    } <= set(shows_smart)
    assert CollectionOrder.EPISODE_ADDED_DESC not in available_orders(
        ServerType.PLEX, MediaType.MOVIE, smart=True
    )
    assert CollectionOrder.EPISODE_ADDED_DESC not in available_orders(
        ServerType.PLEX, MediaType.SHOW, smart=False
    )


def test_a_tmdb_fact_is_tested_through_a_label_even_where_plex_names_it() -> None:
    assert labelled_field(FilterField.NETWORK, ServerType.PLEX, MediaType.SHOW)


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
        _field(FilterField.DECADE, FilterOperator.IS, 1970)
    ]

    unplayed = FilterGroup(
        conditions=[_field(FilterField.UNPLAYED, FilterOperator.IS, True)]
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
        conditions=[_field(FilterField.GENRE, FilterOperator.IS, "Sci-Fi")]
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


def test_dimensions_start_a_set_with_their_defaults() -> None:
    """Only names and order start from defaults; no dimension limits a set."""
    franchises = DIMENSIONS[SetDimension.FRANCHISE]
    assert (franchises.strip_prefix, franchises.strip_suffix) == ("The ", " Collection")
    assert franchises.order_type is CollectionOrder.RELEASE_ASC


def test_tmdb_title_list_source_available_without_tmdb_key(
    app_config: Settings,
) -> None:
    resolver = SourceResolver(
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
    assert _matches(_item(), _field(field, FilterOperator.IS, asked))


def test_only_text_and_tag_fields_match_ignoring_case() -> None:
    assert {kind for kind in FieldKind if kind.ignores_case} == {
        FieldKind.TEXT,
        FieldKind.TAG,
    }


def test_local_stream_metadata_criteria_evaluate_all_technical_fields() -> None:
    uhd = _item(
        1,
        title="Dune",
        hdr=True,
        dolby_vision=True,
        hdr10_plus=False,
        atmos=True,
        file_size_bytes=12_900_000_000,
        bitrate_kbps=24_500,
        audio_language=["English", "French"],
        subtitle_language=["English", "Spanish"],
        video_codec=["HEVC"],
        audio_codec=["TrueHD"],
        subtitle_codec=["PGS"],
        audio_layout=["7.1"],
    )
    sdr = _item(
        2,
        media_type=MediaType.SHOW,
        title="Classic Show",
        hdr=False,
        dolby_vision=False,
        hdr10_plus=True,
        atmos=False,
        audio_language=["Japanese"],
        subtitle_language=["English"],
        video_codec=["H.264"],
        audio_codec=["AAC"],
        subtitle_codec=["ASS"],
        audio_layout=["Stereo"],
    )

    assert _matches(uhd, _field(FilterField.HDR, FilterOperator.IS, True))
    assert _matches(uhd, _field(FilterField.DOLBY_VISION, FilterOperator.IS, True))
    assert _matches(uhd, _field(FilterField.HDR10_PLUS, FilterOperator.IS, False))
    assert _matches(uhd, _field(FilterField.ATMOS, FilterOperator.IS, True))
    assert _matches(uhd, _field(FilterField.FILE_SIZE, FilterOperator.IS, 12))
    assert _matches(uhd, _field(FilterField.BITRATE, FilterOperator.GTE, 24))
    assert _matches(
        uhd, _field(FilterField.AUDIO_LANGUAGE, FilterOperator.IS, "french")
    )
    assert _matches(
        uhd, _field(FilterField.SUBTITLE_LANGUAGE, FilterOperator.IS, "spanish")
    )
    assert _matches(uhd, _field(FilterField.VIDEO_CODEC, FilterOperator.IS, "hevc"))
    assert _matches(uhd, _field(FilterField.AUDIO_CODEC, FilterOperator.IS, "truehd"))
    assert _matches(uhd, _field(FilterField.SUBTITLE_CODEC, FilterOperator.IS, "pgs"))
    assert _matches(uhd, _field(FilterField.AUDIO_LAYOUT, FilterOperator.IS, "7.1"))

    assert not _matches(sdr, _field(FilterField.HDR, FilterOperator.IS, True))
    assert _matches(sdr, _field(FilterField.HDR10_PLUS, FilterOperator.IS, True))
    assert _matches(
        sdr, _field(FilterField.AUDIO_LANGUAGE, FilterOperator.IS, "japanese")
    )
    assert _matches(sdr, _field(FilterField.SUBTITLE_CODEC, FilterOperator.IS, "ass"))
    assert _matches(sdr, _field(FilterField.AUDIO_LAYOUT, FilterOperator.IS, "stereo"))
    assert not _matches(sdr, _field(FilterField.FILE_SIZE, FilterOperator.GTE, 0))


def test_an_unknown_date_matches_no_date_condition() -> None:
    item = _item(release_date=None)

    assert not _matches(
        item, _field(FilterField.RELEASED, FilterOperator.BEFORE, "2030-01-01")
    )
