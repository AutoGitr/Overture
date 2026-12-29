"""What criteria can test on the servers, and what they select."""

lazy import pytest
lazy from sqlmodel import select

lazy from overture.collection_rules import fields as collection_fields
lazy from overture.config import Settings
lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.session import Database
lazy from overture.domain import (
    CollectionKind,
    CollectionOrder,
    FilterField,
    FilterOperator,
    MediaType,
    ServerType,
    SetDimension,
    SourceType,
)
lazy from overture.schemas.collections import (
    CollectionKindRequest,
    MdblistListRead,
)
lazy from overture.schemas.criteria import (
    FieldCondition,
    FilterGroup,
)
lazy from overture.services.collections.recommend import recommend_kind
lazy from overture.utils.errors import (
    InvalidRequestError,
)
lazy from tests.helpers.collection_fakes import (
    Manager,
    beside,
    where,
)
lazy from tests.helpers.collection_helpers import (
    library_rule,
    titles,
)
lazy from tests.helpers.collection_workflows import create, preview_rule, with_jellyfin
lazy from tests.helpers.term_helpers import assign


async def test_capabilities_follow_the_server(
    manager: Manager, keyed_config: Settings
) -> None:
    plex = manager.service.discovery.capabilities(MediaType.MOVIE)
    assert plex.server_types == [ServerType.PLEX]
    assert CollectionOrder.CUSTOM in plex.orders
    assert CollectionOrder.CUSTOM not in plex.smart_orders
    fields = {field.field: field for field in plex.fields}
    assert (
        fields[FilterField.AGE_RATING].local,
        fields[FilterField.AGE_RATING].smart,
    ) == (
        False,
        True,
    )
    assert (fields[FilterField.HDR].local, fields[FilterField.HDR].smart) == (
        True,
        True,
    )
    assert FilterField.NETWORK not in fields
    sources = {source.type: source.unavailable for source in plex.sources}
    # Only sources that can hold movies are offered for movie collections.
    assert SourceType.SONARR_TAG not in sources
    assert SourceType.RADARR_TAG in sources
    assert sources[SourceType.MDBLIST] is None
    shows = {
        source.type
        for source in manager.service.discovery.capabilities(MediaType.SHOW).sources
    }
    assert SourceType.SONARR_TAG in shows
    assert not shows & {SourceType.RADARR_TAG, SourceType.TMDB_COLLECTION}
    assert SetDimension.FRANCHISE in {entry.dimension for entry in plex.dimensions}

    jellyfin = beside(manager, keyed_config)
    capabilities = jellyfin.service.discovery.capabilities(MediaType.MOVIE)
    assert capabilities.server_types == [ServerType.JELLYFIN]
    # A smart collection stays regular there, in an order Jellyfin keeps.
    assert capabilities.smart_orders == capabilities.orders
    labels = {field.field: field.label for field in capabilities.fields}
    assert labels[FilterField.LABEL] == "Tag"
    assert FilterField.UNPLAYED not in labels


async def test_mdblist_lists_name_their_owner_and_size(manager: Manager) -> None:
    assert await manager.service.discovery.mdblist_lists("Top") == [
        MdblistListRead(id=5, name="Top picks", owner="gary", items=9)
    ]


async def test_field_values_count_library_metadata_or_ask_plex(
    manager: Manager,
    database: Database,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    genres = await manager.service.discovery.field_values(
        MediaType.MOVIE, "1:movies", FilterField.GENRE
    )
    assert [(entry.value, entry.count) for entry in genres] == [("Action", 3)]
    async with database.write_session() as session:
        item = await session.get(MediaItem, manager.ids[0])
        assert item is not None
        await assign(session, item, audio_language=["English"])
    languages = await manager.service.discovery.field_values(
        MediaType.MOVIE, "1:movies", FilterField.AUDIO_LANGUAGE
    )
    assert [(entry.value, entry.count) for entry in languages] == [("English", 1)]

    # A tag field Plex alone evaluates is asked of Plex without counts.
    spec = collection_fields.FIELDS[FilterField.AUDIO_LANGUAGE]
    plex_only = collection_fields.FieldSpec(
        spec.label, spec.kind, spec.plex, local=frozenset()
    )
    monkeypatch.setattr(
        collection_fields,
        "FIELDS",
        {**collection_fields.FIELDS, FilterField.AUDIO_LANGUAGE: plex_only},
    )
    manager.provider.choices = {"audioLanguage": [("fre", "French")]}
    plex_languages = await manager.service.discovery.field_values(
        MediaType.MOVIE, "1:movies", FilterField.AUDIO_LANGUAGE
    )
    assert [entry.value for entry in plex_languages] == ["French"]

    saga = await create(manager)
    collections = await manager.service.discovery.field_values(
        MediaType.MOVIE, "1:movies", FilterField.COLLECTION
    )
    # Criteria hold a collection's ID, which people choose by its title.
    assert [(entry.value, entry.label, entry.count) for entry in collections] == [
        (str(saga), "Saga", 3)
    ]


async def test_field_values_without_a_library_span_every_library_of_the_type(
    manager: Manager,
) -> None:
    saga = await create(manager)
    discovery = manager.service.discovery

    # A library filter tests every library, so it is offered their values.
    collections = await discovery.field_values(
        MediaType.MOVIE, None, FilterField.COLLECTION
    )
    genres = await discovery.field_values(MediaType.MOVIE, None, FilterField.GENRE)
    shows = await discovery.field_values(MediaType.SHOW, None, FilterField.GENRE)
    # What only Plex can test is no library filter's to offer.
    manager.provider.choices = {"audioLanguage": [("eng", "English")]}
    languages = await discovery.field_values(
        MediaType.MOVIE, None, FilterField.AUDIO_LANGUAGE
    )

    assert [(entry.value, entry.label, entry.count) for entry in collections] == [
        (str(saga), "Saga", 3)
    ]
    assert [(entry.value, entry.count) for entry in genres] == [("Action", 3)]
    assert [entry.value for entry in shows] == ["Animation"]
    assert languages == []


async def test_keyword_values_list_the_common_first_and_add_tmdb_matches(
    manager: Manager, database: Database
) -> None:
    async with database.write_session() as session:
        for index, item_id in enumerate(manager.ids):
            item = await session.get(MediaItem, item_id)
            assert item is not None
            await assign(
                session,
                item,
                tmdb_keyword=["christmas eve", *(["sequel"] if index else [])],
            )

    every = await manager.service.discovery.field_values(
        MediaType.MOVIE, "1:movies", FilterField.TMDB_KEYWORD
    )
    typed = await manager.service.discovery.field_values(
        MediaType.MOVIE, "1:movies", FilterField.TMDB_KEYWORD, " Christ "
    )

    assert [(entry.value, entry.count) for entry in every] == [
        ("christmas eve", 3),
        ("sequel", 2),
    ]
    # TMDB adds keywords no title has yet, after those titles have.
    assert [(entry.value, entry.count) for entry in typed] == [
        ("christmas eve", 3),
        ("christmas", 0),
    ]
    assert manager.tmdb.keyword_queries == ["christ"]


async def test_list_arr_tags(manager: Manager) -> None:
    radarr_tags = await manager.service.arr.tags(MediaType.MOVIE)
    assert len(radarr_tags) == 1
    assert radarr_tags[0].id == 1
    assert radarr_tags[0].label == "4k"

    sonarr_tags = await manager.service.arr.tags(MediaType.SHOW)
    assert len(sonarr_tags) == 1
    assert sonarr_tags[0].id == 2
    assert sonarr_tags[0].label == "anime"


async def test_previews_count_members_before_saving(manager: Manager) -> None:
    [local] = await preview_rule(
        manager,
        library_rule(
            where(FilterField.YEAR, FilterOperator.GTE, 2000),
            order_type=CollectionOrder.TITLE_ASC,
        ),
    )
    assert (local.member_count, local.members) == (
        2,
        ["Manual", "Second"],
    )
    [smart] = await preview_rule(
        manager,
        library_rule(where(FilterField.HDR, FilterOperator.IS, value=True), smart=True),
    )
    assert (smart.member_count, smart.members) == (
        1,
        ["First", "Second"],
    )
    # Plex answers for a smart collection even where Overture knows the field.
    await preview_rule(
        manager,
        library_rule(
            where(FilterField.YEAR, FilterOperator.GTE, 2000),
            order_type=CollectionOrder.ADDED_DESC,
            smart=True,
        ),
    )
    assert manager.provider.queries[-1] == "sort=addedAt%3Adesc&year%3E=2000"


@pytest.mark.parametrize(
    ("criteria", "order", "expected"),
    [
        # Native filters alone suit a smart collection, which Plex keeps current.
        (
            where(FilterField.STUDIO, FilterOperator.IS, "Studio"),
            CollectionOrder.TITLE_ASC,
            (CollectionKind.SMART, "Plex filters every condition natively"),
        ),
        (
            where(FilterField.AGE_RATING, FilterOperator.GTE, 16),
            CollectionOrder.TITLE_ASC,
            (CollectionKind.SMART, "Only Plex can test Minimum age is at least."),
        ),
        (
            titles(11),
            CollectionOrder.TITLE_ASC,
            (CollectionKind.REGULAR, "Lists and tags have no Plex filter"),
        ),
        (
            where(FilterField.TMDB_RATING, FilterOperator.GTE, 7),
            CollectionOrder.TITLE_ASC,
            (CollectionKind.REGULAR, "Plex has no filter for TMDB rating is at least"),
        ),
        # Only Plex tests Minimum age, and a smart collection tests TMDB facts by label.
        (
            FilterGroup(
                conditions=[
                    FieldCondition(
                        field=FilterField.AGE_RATING,
                        operator=FilterOperator.GTE,
                        value=16,
                    ),
                    FieldCondition(
                        field=FilterField.TMDB_RATING,
                        operator=FilterOperator.GTE,
                        value=7,
                    ),
                ]
            ),
            CollectionOrder.TITLE_ASC,
            (CollectionKind.SMART, "Only Plex can test Minimum age is at least."),
        ),
        # Neither kind can test both, so the rule itself has to change.
        (
            FilterGroup(
                conditions=[
                    FieldCondition(
                        field=FilterField.AGE_RATING,
                        operator=FilterOperator.GTE,
                        value=16,
                    ),
                    FieldCondition(
                        field=FilterField.RESOLUTION,
                        operator=FilterOperator.IS_NOT,
                        value="4k",
                    ),
                ]
            ),
            CollectionOrder.TITLE_ASC,
            None,
        ),
        (
            where(FilterField.STUDIO, FilterOperator.IS, "Studio"),
            CollectionOrder.CUSTOM,
            (CollectionKind.REGULAR, "Plex cannot keep a custom order."),
        ),
    ],
)
def test_kind_recommendation_follows_what_plex_can_evaluate(
    criteria: FilterGroup,
    order: CollectionOrder,
    expected: tuple[CollectionKind, str] | None,
) -> None:
    found = recommend_kind(criteria, media_type=MediaType.MOVIE, order=order)
    if expected is None:
        assert found is None
    else:
        assert found is not None
        assert found.kind is expected[0]
        assert found.reason.startswith(expected[1])


def test_shows_that_are_not_hdr_suit_a_regular_collection() -> None:
    criteria = where(FilterField.HDR, FilterOperator.IS_NOT, True)
    found = recommend_kind(
        criteria,
        media_type=MediaType.SHOW,
        order=CollectionOrder.TITLE_ASC,
    )
    assert found is not None
    assert found.kind is CollectionKind.REGULAR


async def test_preview_counts_titles_tmdb_has_not_described_yet(
    manager: Manager, database: Database
) -> None:
    async with database.write_session() as session:
        item = await session.get(MediaItem, manager.ids[0])
        assert item is not None
        item.tmdb_checked_id = item.tmdb_id
        session.add(item)

    [keyword] = await preview_rule(
        manager,
        library_rule(where(FilterField.TMDB_KEYWORD, FilterOperator.IS, "christmas")),
    )
    [studio] = await preview_rule(
        manager, library_rule(where(FilterField.STUDIO, FilterOperator.IS, "Studio"))
    )

    assert (keyword.member_count, keyword.tmdb_unread) == (0, 2)
    assert studio.tmdb_unread == 0


async def test_the_kind_is_recommended_without_a_preview(manager: Manager) -> None:
    recommendation = await manager.service.discovery.recommend(
        CollectionKindRequest(
            rule=library_rule(titles(11)),
        )
    )
    assert recommendation is not None
    assert recommendation.kind is CollectionKind.REGULAR


async def test_shows_list_the_resolutions_their_episodes_come_in(
    manager: Manager, database: Database
) -> None:
    async with database.write_session() as session:
        show = (
            await session.exec(
                select(MediaItem).where(MediaItem.title == "Anime Series")
            )
        ).one()
        await assign(session, show, resolution=["4k", "1080"])

    values = await manager.service.discovery.field_values(
        MediaType.SHOW, "1:shows", FilterField.RESOLUTION
    )

    # Sync stores Plex's keys, which every server's resolutions are named as.
    assert [(value.value, value.count) for value in values] == [("1080", 1), ("4k", 1)]


async def test_a_title_two_libraries_hold_counts_once_for_each_value(
    manager: Manager, keyed_config: Settings, database: Database
) -> None:
    both = await with_jellyfin(manager, keyed_config)
    async with database.write_session() as session:
        unknown = await session.get_one(MediaItem, manager.ids[1])
        unknown.studio = None
        session.add(unknown)

    studios = await both.service.discovery.field_values(
        MediaType.MOVIE, None, FilterField.STUDIO
    )

    assert [(entry.value, entry.count) for entry in studios] == [("Studio", 2)]


async def test_fields_only_plex_tests_are_neither_listed_nor_advised_on_elsewhere(
    manager: Manager, keyed_config: Settings
) -> None:
    jellyfin = beside(manager, keyed_config)
    rule = library_rule(where(FilterField.GENRE, FilterOperator.IS, "Action"))

    with pytest.raises(InvalidRequestError, match="cannot list the"):
        await jellyfin.service.discovery.field_values(
            MediaType.MOVIE, "1:movies", FilterField.AGE_RATING
        )
    assert (
        await jellyfin.service.discovery.recommend(CollectionKindRequest(rule=rule))
        is None
    )
