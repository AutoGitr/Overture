"""Plex smart filters read back into the criteria that compile to them."""

lazy import pytest

lazy from overture.collection_rules.fields import (
    FIELDS,
    available_orders,
    field_available,
    plex_tests,
)
lazy from overture.domain import (
    CollectionOrder,
    FieldKind,
    FilterField,
    FilterOperator,
    MediaType,
    ServerType,
)
lazy from overture.media_servers.plex.query import (
    PlexChoices,
    UnmappableFilterError,
    choice_keys,
    compile_plex_query,
    decompile_plex_query,
    plex_field,
    tag_keys,
)
lazy from overture.schemas.criteria import (
    FieldCondition,
    FilterGroup,
    MdblistSource,
    SourceCondition,
)
lazy from overture.utils.errors import InvalidRequestError
lazy from tests.helpers.collection_helpers import on_field

_VALUES: dict[FieldKind, tuple[FilterOperator, str | int | bool]] = {
    FieldKind.TEXT: (FilterOperator.STARTS_WITH, "Alien"),
    FieldKind.TAG: (FilterOperator.IS, "Action"),
    FieldKind.NUMBER: (FilterOperator.GTE, 7),
    FieldKind.DATE: (FilterOperator.IN_LAST, 30),
    FieldKind.BOOLEAN: (FilterOperator.IS, True),
}

_CASES = [
    (field, media_type)
    for field, spec in FIELDS.items()
    for media_type in sorted(spec.media_types)
    if plex_tests(field, media_type)
]


def _query(
    criteria: FilterGroup,
    media_type: MediaType = MediaType.MOVIE,
    *,
    order: CollectionOrder = CollectionOrder.TITLE_ASC,
    limit: int | None = None,
    choices: PlexChoices = frozendict(),
) -> str:
    """The query Plex evaluates for *criteria*, by title and whole by default."""
    return compile_plex_query(
        criteria, media_type=media_type, order=order, limit=limit, choices=choices
    )


def _round_trip(
    criteria: FilterGroup, media_type: MediaType, name: str = "Action"
) -> FilterGroup:
    tags = {
        plex_field(condition.field).key_for(media_type)
        for condition in criteria.field_conditions()
        if plex_field(condition.field).type == "tag"
    }
    query = _query(
        criteria,
        media_type=media_type,
        order=CollectionOrder.ADDED_DESC,
        limit=25,
        choices={key: choice_keys([("12", name)]) for key in tags},
    )
    decompiled = decompile_plex_query(
        query, media_type=media_type, names={key: {"12": name} for key in tags}
    )
    assert (decompiled.order, decompiled.limit) == (CollectionOrder.ADDED_DESC, 25)
    return decompiled.criteria


@pytest.mark.parametrize(("field", "media_type"), _CASES)
def test_every_compilable_field_reads_back_as_written(
    field: FilterField, media_type: MediaType
) -> None:
    operator, value = _VALUES[FIELDS[field].kind]
    if FIELDS[field].kind is FieldKind.TEXT and plex_field(field).type == "tag":
        operator = FilterOperator.IS
    if plex_field(field).keyed:
        value = "12"
    if FIELDS[field].by_id:
        value = "7"
    if field is FilterField.DECADE:
        # A decade compiles to a year range; only "is" reads back as a decade.
        operator, value = FilterOperator.IS, 1990
    criteria = FilterGroup(
        conditions=[FieldCondition(field=field, operator=operator, value=value)]
    )

    assert _round_trip(criteria, media_type, str(value)) == criteria


def test_groups_decades_and_negated_tags_read_back() -> None:
    criteria = FilterGroup(
        mode="any",
        conditions=[
            FieldCondition(
                field=FilterField.DECADE, operator=FilterOperator.IS, value=1990
            ),
            FieldCondition(
                field=FilterField.GENRE, operator=FilterOperator.IS_NOT, value="Action"
            ),
        ],
        groups=[
            FilterGroup(
                conditions=[
                    FieldCondition(field=FilterField.TITLE, value="Alien"),
                    FieldCondition(
                        field=FilterField.RELEASED,
                        operator=FilterOperator.BEFORE,
                        value="2001-02-03",
                    ),
                ]
            )
        ],
    )

    assert _round_trip(criteria, MediaType.MOVIE) == criteria


def test_unmappable_filters_are_listed() -> None:
    with pytest.raises(UnmappableFilterError) as raised:
        decompile_plex_query(
            "sort=titleSort&unknownField%3D=1&genre=99",
            media_type=MediaType.MOVIE,
            names={"genre": {"12": "Action"}},
        )
    assert raised.value.terms == ["unknownField==1", "genre=99"]


@pytest.mark.parametrize(
    ("query", "unplayed"),
    [("unwatched=1", True), ("unwatched%21=1", False), ("unwatched=0", False)],
)
def test_booleans_read_back_as_plex_and_overture_write_them(
    query: str, *, unplayed: bool
) -> None:
    decompiled = decompile_plex_query(query, media_type=MediaType.MOVIE, names={})

    assert decompiled.criteria.conditions == [
        FieldCondition(field=FilterField.UNPLAYED, value=unplayed)
    ]


def test_resolutions_read_back_as_the_keys_sync_stores() -> None:
    decompiled = decompile_plex_query(
        "resolution=4k",
        media_type=MediaType.MOVIE,
        names={"resolution": {"4k": "4K", "1080": "1080p"}},
    )

    assert decompiled.criteria.conditions == [
        FieldCondition(field=FilterField.RESOLUTION, value="4k")
    ]


@pytest.mark.parametrize(
    "operator",
    [
        FilterOperator.IS,
        FilterOperator.IS_NOT,
        FilterOperator.GT,
        FilterOperator.GTE,
        FilterOperator.LT,
        FilterOperator.LTE,
    ],
)
def test_whole_minutes_compile_to_plex_milliseconds_and_back(
    operator: FilterOperator,
) -> None:
    criteria = FilterGroup(
        conditions=[
            FieldCondition(field=FilterField.DURATION, operator=operator, value=5)
        ]
    )

    decompiled = _round_trip(criteria, MediaType.MOVIE)

    # "Greater than 5" is "at least 6" in whole minutes, and so on.
    shifted = {
        FilterOperator.GT: (FilterOperator.GTE, 6),
        FilterOperator.LTE: (FilterOperator.LT, 6),
    }
    expected_operator, expected_value = shifted.get(operator, (operator, 5))
    assert decompiled.conditions == [
        FieldCondition(
            field=FilterField.DURATION, operator=expected_operator, value=expected_value
        )
    ]


def test_plex_query_uses_documented_operators_and_tag_keys() -> None:
    criteria = FilterGroup(
        conditions=[
            on_field(FilterField.TITLE, FilterOperator.IS, "12 Angry Men"),
            on_field(FilterField.STUDIO, FilterOperator.DOES_NOT_CONTAIN, "Fox"),
            on_field(FilterField.GENRE, FilterOperator.IS, "action"),
            on_field(FilterField.COUNTRY, FilterOperator.IS_NOT, "Atlantis"),
            on_field(FilterField.YEAR, FilterOperator.GTE, 1990),
            on_field(FilterField.USER_RATING, FilterOperator.LTE, 7),
            on_field(FilterField.DURATION, FilterOperator.LT, 60),
            on_field(FilterField.ADDED, FilterOperator.IN_LAST, 30),
            on_field(FilterField.RELEASED, FilterOperator.BEFORE, "2000-01-01"),
            on_field(FilterField.UNPLAYED, FilterOperator.IS_NOT, True),
        ]
    )
    query = _query(
        criteria,
        order=CollectionOrder.CRITIC_RATING_DESC,
        limit=50,
        choices={"genre": choice_keys([("12", "Action")])},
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
        conditions=[on_field(FilterField.COLLECTION, FilterOperator.IS, "812")]
    )
    query = _query(
        criteria,
        choices=choices,
    )
    assert "collection=40" in query.split("&")


def test_plex_query_works_around_what_plex_ignores_and_names_show_fields() -> None:
    criteria = FilterGroup(
        conditions=[
            on_field(FilterField.DECADE, FilterOperator.IS_NOT, 1990),
            on_field(FilterField.AUDIO_LANGUAGE, FilterOperator.IS_NOT, "English"),
            on_field(FilterField.AUDIO_LANGUAGE, FilterOperator.IS, "english"),
            on_field(FilterField.UNPLAYED, FilterOperator.IS, True),
        ]
    )
    query = _query(
        criteria,
        media_type=MediaType.SHOW,
        choices={
            "episode.audioLanguage": choice_keys(
                [("en", "English"), ("en-US", "English"), ("sv", "Svenska")]
            )
        },
    )
    # Plex ignores "decade!=", lists English under two keys and tests a show's
    # audio on its episodes and its unplayed episodes as "unwatchedLeaves".
    assert query.split("&") == [
        "sort=titleSort",
        "push=1",
        "year%3C%3C=1990",
        "or=1",
        "year%3E=2000",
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
    query = _query(
        FilterGroup(
            conditions=[
                on_field(FilterField.TITLE, FilterOperator.IS, title),
                on_field(FilterField.TITLE, FilterOperator.IS_NOT, title),
            ]
        ),
        media_type=MediaType.SHOW,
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
                    on_field(FilterField.LABEL, FilterOperator.IS, "Kids"),
                    on_field(FilterField.HDR, FilterOperator.IS, True),
                ]
            ),
            FilterGroup(),
        ],
    )
    assert tag_keys(criteria, MediaType.MOVIE) == {"label"}
    query = _query(
        criteria,
        order=CollectionOrder.RANDOM,
        choices={"label": choice_keys([("7", source.label), ("8", "Kids")])},
    )
    assert query == "sort=random&label=7&or=1&push=1&label=8&and=1&hdr=1&pop=1"


def test_plex_tests_fields_it_lacks_through_overture_labels() -> None:
    language = on_field(FilterField.ORIGINAL_LANGUAGE, FilterOperator.IS, "ja")
    criteria = FilterGroup(
        conditions=[language, on_field(FilterField.GENRE, FilterOperator.IS, "Drama")]
    )
    label = language.label
    assert label == "overture:field:original_language:is:ja"
    assert tag_keys(criteria, MediaType.MOVIE) == {
        "genre",
        "label",
    }
    query = _query(
        criteria,
        choices={
            "label": choice_keys([("9", label)]),
            "genre": choice_keys([("4", "Drama")]),
        },
    )
    assert query == "sort=titleSort&label=9&and=1&genre=4"


def test_plex_show_queries_test_media_fields_on_episodes() -> None:
    criteria = FilterGroup(
        conditions=[
            on_field(FilterField.RESOLUTION, FilterOperator.IS, "4K"),
            on_field(FilterField.DOLBY_VISION, FilterOperator.IS, True),
            on_field(FilterField.HDR10_PLUS, FilterOperator.IS_NOT, True),
            on_field(FilterField.AGE_RATING, FilterOperator.LT, 13),
        ]
    )
    assert tag_keys(criteria, MediaType.SHOW) == {"episode.resolution"}
    query = _query(
        criteria,
        media_type=MediaType.SHOW,
        choices={"episode.resolution": choice_keys([("4k", "4K")])},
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


def test_plex_tests_show_episodes_files_and_subtitles_in_its_own_units() -> None:
    shows = _query(
        FilterGroup(
            conditions=[
                on_field(FilterField.EPISODE_ADDED, FilterOperator.IN_LAST, 14),
                on_field(FilterField.EPISODE_LAST_PLAYED, FilterOperator.IN_LAST, 30),
                on_field(FilterField.FILE_SIZE, FilterOperator.GT, 2),
            ]
        ),
        media_type=MediaType.SHOW,
        order=CollectionOrder.EPISODE_ADDED_DESC,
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
    movies = _query(
        FilterGroup(
            conditions=[
                on_field(FilterField.BITRATE, FilterOperator.GTE, 20),
                on_field(FilterField.SUBTITLE_CODEC, FilterOperator.IS, "SRT"),
            ]
        ),
        choices={"subtitleCodec": choice_keys([("srt", "SRT")])},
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


def test_five_minutes_is_any_duration_up_to_six() -> None:
    query = _query(
        FilterGroup(
            conditions=[
                FieldCondition(
                    field=FilterField.DURATION, operator=FilterOperator.IS, value=5
                )
            ]
        ),
    )

    assert query.endswith("push=1&duration%3E=300000&and=1&duration%3C%3C=360000&pop=1")


def test_show_filters_plex_web_scopes_to_the_show_read_back() -> None:
    decompiled = decompile_plex_query(
        "show.title=War&show.unwatchedLeaves=1&show.actor=337778&show.title%21=Staged",
        media_type=MediaType.SHOW,
        names={"actor": {"337778": "Michael Palin"}},
    )

    assert decompiled.criteria.conditions == [
        FieldCondition(
            field=FilterField.TITLE, operator=FilterOperator.CONTAINS, value="War"
        ),
        FieldCondition(field=FilterField.UNPLAYED, value=True),
        FieldCondition(field=FilterField.ACTOR, value="Michael Palin"),
        FieldCondition(
            field=FilterField.TITLE,
            operator=FilterOperator.DOES_NOT_CONTAIN,
            value="Staged",
        ),
    ]


@pytest.mark.parametrize(
    ("operator", "read_back"),
    [
        (FilterOperator.IS_NOT, (FilterField.DECADE, FilterOperator.IS_NOT, 1990)),
        (FilterOperator.GT, (FilterField.YEAR, FilterOperator.GTE, 2000)),
        (FilterOperator.GTE, (FilterField.YEAR, FilterOperator.GTE, 1990)),
        (FilterOperator.LT, (FilterField.YEAR, FilterOperator.LT, 1990)),
        (FilterOperator.LTE, (FilterField.YEAR, FilterOperator.LT, 2000)),
    ],
)
def test_decades_compile_to_the_years_they_hold(
    operator: FilterOperator, read_back: tuple[FilterField, FilterOperator, int]
) -> None:
    criteria = FilterGroup(
        conditions=[
            FieldCondition(field=FilterField.DECADE, operator=operator, value=1990)
        ]
    )

    field, expected, value = read_back
    assert _round_trip(criteria, MediaType.MOVIE).conditions == [
        FieldCondition(field=field, operator=expected, value=value)
    ]


@pytest.mark.parametrize(
    ("operator", "value"),
    [
        (FilterOperator.BEFORE, "2001-02-03"),
        (FilterOperator.AFTER, "2001-02-03"),
        (FilterOperator.IN_LAST, 30),
        (FilterOperator.NOT_IN_LAST, 30),
    ],
)
def test_dates_read_back_as_written(operator: FilterOperator, value: str | int) -> None:
    criteria = FilterGroup(
        conditions=[
            FieldCondition(field=FilterField.ADDED, operator=operator, value=value)
        ]
    )

    assert _round_trip(criteria, MediaType.MOVIE) == criteria


@pytest.mark.parametrize(
    ("query", "unmappable"),
    [
        ("sort=lastViewedAt%3Adesc-unknown", "sort=lastViewedAt:desc-unknown"),
        ("year=1990&and=1&year=1991&or=1&year=1992", "a group mixing and with or"),
        ("genre=12,13", "genre=12,13"),
        ("addedAt%3E%3E=-6mon", "addedAt>>=-6mon"),
    ],
)
def test_terms_criteria_cannot_express_are_refused(query: str, unmappable: str) -> None:
    with pytest.raises(UnmappableFilterError) as raised:
        decompile_plex_query(
            query,
            media_type=MediaType.MOVIE,
            names={"genre": {"12": "Action", "13": "Drama"}},
        )

    assert raised.value.terms == [unmappable]


def test_a_year_range_that_is_no_decade_stays_a_range() -> None:
    decompiled = decompile_plex_query(
        "push=1&year%3E=1991&and=1&year%3C%3C=2001&pop=1",
        media_type=MediaType.MOVIE,
        names={},
    )

    assert decompiled.criteria.groups == [
        FilterGroup(
            conditions=[
                FieldCondition(
                    field=FilterField.YEAR, operator=FilterOperator.GTE, value=1991
                ),
                FieldCondition(
                    field=FilterField.YEAR, operator=FilterOperator.LT, value=2001
                ),
            ]
        )
    ]


def test_fields_plex_cannot_filter_by_are_refused() -> None:
    with pytest.raises(InvalidRequestError, match="cannot test"):
        plex_field(FilterField.FOLDER)


@pytest.mark.parametrize(
    "query",
    [
        # Half an hour and an hour, not one unit apart.
        "push=1&duration%3E%3E=1800000&duration%3C%3C=3600000&pop=1",
        # A group of one, and one holding another.
        "push=1&push=1&duration%3E%3E=1800000&pop=1&pop=1",
    ],
)
def test_groups_the_compiler_never_writes_stay_groups(query: str) -> None:
    read = decompile_plex_query(query, media_type=MediaType.MOVIE, names={})

    assert len(read.criteria.groups) == 1


def test_one_negated_tag_under_two_keys_reads_back_as_one_condition() -> None:
    """Two people of a name are two tags, so *is not* excludes both."""
    read = decompile_plex_query(
        "push=1&actor%21=7&and=1&actor%21=8&pop=1",
        media_type=MediaType.MOVIE,
        names={"actor": {"7": "Ann", "8": "Ann"}},
    )

    assert read.criteria.conditions == [
        FieldCondition(
            field=FilterField.ACTOR, operator=FilterOperator.IS_NOT, value="Ann"
        )
    ]
