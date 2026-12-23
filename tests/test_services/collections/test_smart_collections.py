"""Smart collections: Plex's filters, and the labels standing in for what it lacks."""

lazy import pytest

lazy from overture.config import Settings
lazy from overture.db.models.media_collection import CollectionLibrary, MediaCollection
lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.session import Database
lazy from overture.domain import (
    CollectionFiltering,
    CollectionKind,
    CollectionOrder,
    FilterField,
    FilterOperator,
    MediaType,
    TmdbChart,
    TmdbPersonRole,
)
lazy from overture.repositories.copies import CopyRepository
lazy from overture.schemas.collections import (
    CollectionMembersUpdate,
)
lazy from overture.schemas.criteria import (
    CollectionSource,
    FieldCondition,
    FilterGroup,
    MdblistSource,
    RadarrTagSource,
    SonarrTagSource,
    SourceCondition,
    TmdbChartSource,
    TmdbCollectionSource,
    TmdbItemSource,
    TmdbListSource,
    TmdbPersonSource,
)
lazy from overture.services.collections.sources import (
    condition_label,
    source_label,
)
lazy from overture.utils.errors import (
    ConflictError,
    InvalidRequestError,
)
lazy from tests.helpers.collection_fakes import (
    Manager,
    where,
)
lazy from tests.helpers.collection_helpers import (
    library_rule,
    spanning_rule,
    titles,
)
lazy from tests.helpers.collection_workflows import (
    choose,
    create,
    created,
    edit,
    preview_rule,
    save,
    save_group,
    stored_labels,
    with_jellyfin,
)
lazy from tests.helpers.media_servers import (
    TEST_SERVER_ID,
)


async def test_smart_collections_label_sources_and_filter_by_plex_keys(
    manager: Manager,
) -> None:
    requested = SourceCondition(source=MdblistSource(identifiers=["user/requests"]))
    label = source_label(requested)
    manager.provider.choices = {"label": [("5", label)]}
    detail = await created(
        manager,
        library_rule(
            FilterGroup(
                conditions=[
                    FieldCondition(
                        field=FilterField.YEAR,
                        operator=FilterOperator.GTE,
                        value=2000,
                    ),
                    requested,
                    FieldCondition(
                        field=FilterField.UNPLAYED,
                        operator=FilterOperator.IS,
                        value=True,
                    ),
                ],
            ),
            smart=True,
            order_type=CollectionOrder.ADDED_DESC,
            collection_filtering=CollectionFiltering.USER,
        ),
        title="Requests",
    )
    assert detail.kind is CollectionKind.SMART
    assert manager.provider.synced_labels == [(label, ["m0", "m1"], [])]
    assert manager.provider.smart_filters["1"] == (
        "sort=addedAt%3Adesc&year%3E=2000&and=1&label=5&and=1&unwatched=1"
    )
    assert {
        item_id: label in labels
        for item_id, labels in (await stored_labels(manager)).items()
    } == {"m0": True, "m1": True, "m2": False}

    manager.lists.ids = [13]
    result = await manager.service.rules.sync(detail.id)
    assert [change.added for change in result.changes] == [0]
    assert manager.provider.synced_labels[-1] == (label, ["m2"], ["m0", "m1"])

    # Without a smart collection filtering on it, Overture removes the label.
    await manager.service.editor.delete(detail.id)
    assert manager.provider.synced_labels[-1] == (label, [], ["m2"])


async def test_smart_collections_test_fields_plex_lacks_through_labels(
    manager: Manager, database: Database
) -> None:
    async with database.write_session() as session:
        first = await session.get(MediaItem, manager.ids[0])
        assert first is not None
        first.original_language = "ja"
        session.add(first)
    japanese = FieldCondition(field=FilterField.ORIGINAL_LANGUAGE, value="ja")
    label = condition_label(japanese)
    manager.provider.choices = {"label": [("7", label)]}

    detail = await created(
        manager,
        library_rule(
            FilterGroup(conditions=[japanese]),
            smart=True,
            order_type=CollectionOrder.TITLE_ASC,
        ),
        title="Japanese",
    )

    assert detail.kind is CollectionKind.SMART
    assert manager.provider.synced_labels == [(label, ["m0"], [])]
    assert manager.provider.smart_filters["1"] == "sort=titleSort&label=7"
    # Its Plex filter reads Overture's label, so it cannot be left unmanaged.
    with pytest.raises(ConflictError, match="labels only Overture keeps"):
        await manager.service.adoption.orphan(detail.id)


async def test_an_item_keeps_each_label_a_smart_collection_tests(
    manager: Manager,
) -> None:
    listed = SourceCondition(source=MdblistSource(identifiers=["user/requests"]))
    named = FieldCondition(field=FilterField.TMDB_ID, value="11")
    labels = {source_label(listed), condition_label(named)}
    manager.provider.choices = {"label": [(label, label) for label in labels]}

    await created(
        manager,
        library_rule(FilterGroup(conditions=[listed, named]), smart=True),
    )

    assert manager.provider.labels["m0"] >= labels
    assert set((await stored_labels(manager))["m0"]) >= labels


async def test_unused_labels_go_whatever_kept_them_until_then(
    manager: Manager, database: Database
) -> None:
    """A label goes at the first sync that can take it, in Plex's own spelling."""
    named = where(FilterField.TMDB_ID, FilterOperator.IS, "11")
    label = condition_label(named.field_conditions()[0])
    manager.provider.choices = {"label": [("7", label)]}
    identity = (await created(manager, library_rule(named, smart=True))).id
    # Plex capitalises a label, which a library sync then stores.
    spelled = label.capitalize()
    manager.provider.labels["m0"] = {spelled}
    async with database.write_session() as session:
        await CopyRepository(session).relabel(
            "1:movies", manager.ids, spelled, {manager.ids[0]}
        )

    await edit(
        manager,
        identity,
        rule=library_rule(
            where(FilterField.GENRE, FilterOperator.IS, "Action"), smart=True
        ),
    )
    manager.provider.unreadable = True
    failed = await manager.service.rules.sync(identity)
    assert failed.errors
    # The copy still filters on the label it was made with.
    assert manager.provider.labels["m0"] == {spelled}

    manager.provider.unreadable = False
    await manager.service.rules.sync(identity)
    assert manager.provider.labels["m0"] == set()
    assert spelled not in (await stored_labels(manager))["m0"]


async def test_labels_leave_a_library_with_its_smart_collection(
    manager: Manager,
) -> None:
    named = where(FilterField.TMDB_ID, FilterOperator.IS, "11")
    label = condition_label(named.field_conditions()[0])
    manager.provider.choices = {"label": [("7", label)]}
    detail = await created(
        manager,
        spanning_rule({"1:movies": named, "1:shows": named}, smart=True),
    )
    assert manager.provider.labels["m0"] == {label}

    await edit(
        manager,
        detail.id,
        rule=spanning_rule({"1:shows": named}, smart=True),
    )
    await manager.service.rules.sync(detail.id)

    assert manager.provider.labels["m0"] == set()


async def test_a_label_plex_keeps_leaves_the_collection_deleted(
    manager: Manager,
) -> None:
    named = where(FilterField.TMDB_ID, FilterOperator.IS, "11")
    label = condition_label(named.field_conditions()[0])
    manager.provider.choices = {"label": [("7", label)]}
    detail = await created(manager, library_rule(named, smart=True))
    manager.publisher.events.clear()
    manager.provider.refuses_labels = True

    await manager.service.editor.delete(detail.id)

    assert manager.provider.deleted == ["1"]
    assert await manager.service.reader.listed() == []
    assert ("collections.changed", None) in manager.publisher.events


async def test_regular_and_smart_kinds_replace_the_server_collection(
    manager: Manager,
) -> None:
    identity = await create(manager)
    await edit(
        manager,
        identity,
        rule=library_rule(
            where(FilterField.GENRE, FilterOperator.IS, "Action"),
            smart=True,
            order_type=CollectionOrder.TITLE_ASC,
        ),
    )
    await manager.service.rules.sync(identity)
    assert manager.provider.deleted == ["1"]
    assert manager.provider.smart_filters["2"] == "sort=titleSort&genre=-1"
    smart = await manager.service.reader.get(identity)
    assert smart.kind is CollectionKind.SMART
    with pytest.raises(InvalidRequestError, match="controlled by their criteria"):
        await manager.service.editor.set_members(
            identity,
            CollectionMembersUpdate(
                member_ids=manager.ids, order_type=CollectionOrder.CUSTOM
            ),
        )
    await edit(
        manager,
        identity,
        rule=library_rule(where(FilterField.GENRE, FilterOperator.IS, "Action")),
    )
    await manager.service.rules.sync(identity)
    assert manager.provider.deleted == ["1", "2"]
    regular = await manager.service.reader.get(identity)
    assert regular.kind is CollectionKind.REGULAR
    assert len(regular.member_ids) == 3


def test_source_labels_name_stable_identifiers() -> None:
    def label(source: CollectionSource) -> str:
        return source_label(SourceCondition(source=source))

    assert (
        label(TmdbPersonSource(person_id=5292, roles=[TmdbPersonRole.DIRECTOR]))
        == "overture:tmdb_person:5292:director"
    )
    assert label(MdblistSource(identifiers=["user/list"])) == (
        "overture:mdblist:user/list"
    )
    many = label(TmdbItemSource(tmdb_ids=[1, 2]))
    assert many.startswith("overture:tmdb_item:")
    assert many == label(TmdbItemSource(tmdb_ids=[1, 2]))


async def test_seasonal_smart_collection_sync_creates_server_copy(
    manager: Manager,
) -> None:
    # Inactive smart collection starts withheld with no server_item_id
    detail = await created(
        manager,
        library_rule(
            where(FilterField.GENRE, FilterOperator.IS, "Action"),
            delete_when_inactive=True,
            smart=True,
            order_type=CollectionOrder.RELEASE_DESC,
            active_start_mmdd="01-01",
            active_end_mmdd="01-02",
        ),
        title="Seasonal Smart",
    )
    assert detail.withheld

    # Make it active and sync, which creates the smart collection on Plex
    await choose(
        manager,
        detail.id,
        active_start_mmdd="01-01",
        active_end_mmdd="12-31",
    )
    res = await manager.service.rules.sync(detail.id)
    assert res.skipped is False
    refreshed = await manager.service.reader.get(detail.id)
    assert not refreshed.withheld


async def test_a_smart_collection_tests_a_collection_by_the_index_plex_keys_it_by(
    manager: Manager,
) -> None:
    held = await create(manager, [manager.ids[0]])
    rating_key = (await manager.service.reader.get(held)).copies[0].server_item_id
    # Plex lists its collections by index, with a rating key Overture records.
    manager.provider.choices = {"collection": [("3", rating_key), ("4", "unknown")]}
    await preview_rule(
        manager,
        library_rule(
            where(FilterField.COLLECTION, FilterOperator.IS, str(held)), smart=True
        ),
    )
    assert "collection=3" in manager.provider.queries[-1]


async def test_a_value_plex_leaves_off_its_list_is_found_through_an_item_holding_it(
    manager: Manager,
) -> None:
    # Plex lists no genres here, while the first movie holds Action as key 12.
    manager.provider.item_choices = {("m0", "genre"): [("12", "Action")]}
    await preview_rule(
        manager,
        library_rule(where(FilterField.GENRE, FilterOperator.IS, "Action"), smart=True),
    )
    assert "genre=12" in manager.provider.queries[-1]


async def test_a_smart_collection_is_a_regular_one_on_a_server_without_filters(
    manager: Manager, keyed_config: Settings
) -> None:
    both = await with_jellyfin(manager, keyed_config)
    jellyfin = both.provider
    action = where(FilterField.GENRE, FilterOperator.IS, "Action")
    saved = await save(
        both, spanning_rule({"1:movies": action, "2:movies": action}, smart=True)
    )

    outcome = await both.service.rules.sync(saved.id)

    assert outcome.errors is None
    assert list(manager.provider.smart_filters) == ["1"]
    assert (jellyfin.smart_filters, jellyfin.members) == ({}, {"1": ["j0"]})
    assert (await both.service.reader.get(saved.id)).kind is CollectionKind.SMART

    # One server that cannot answer leaves the other's copy synced.
    manager.provider.unreadable = True
    jellyfin.members["1"] = []
    outcome = await both.service.rules.sync(saved.id)

    assert [(change.server_id, change.error) for change in outcome.changes] == [
        (TEST_SERVER_ID, "Read failed"),
        (2, None),
    ]
    assert jellyfin.members == {"1": ["j0"]}
    rule = (await both.service.reader.get(saved.id)).rule
    assert rule is not None
    assert "Read failed" in (rule.last_error or "")


async def test_preview_smart_collection_with_labelled_fields_evaluates_locally(
    manager: Manager,
) -> None:
    identity = await create(manager)
    await save_group(manager, "Films", order_type=CollectionOrder.RELEASE_ASC)
    [previewed] = await preview_rule(
        manager,
        library_rule(where(FilterField.TMDB_ID, FilterOperator.IS, "11"), smart=True),
        collection_id=identity,
    )
    assert (previewed.member_count, previewed.members) == (1, ["First"])


async def test_a_plex_value_no_title_holds_is_left_to_plex(manager: Manager) -> None:
    await preview_rule(
        manager,
        library_rule(
            where(FilterField.GENRE, FilterOperator.IS, "Unheard"), smart=True
        ),
    )
    assert manager.provider.queries == ["sort=originallyAvailableAt&genre=-1"]


async def test_a_smart_preview_cannot_join_a_list_with_a_field_only_plex_has(
    manager: Manager,
) -> None:
    criteria = FilterGroup(
        conditions=[
            SourceCondition(source=TmdbItemSource(tmdb_ids=[11])),
            FieldCondition(
                field=FilterField.AGE_RATING, operator=FilterOperator.GTE, value=16
            ),
        ]
    )
    with pytest.raises(InvalidRequestError, match="Save the collection to preview"):
        await preview_rule(manager, library_rule(criteria, smart=True))


def test_labels_name_a_source_of_one_thing_by_it() -> None:
    labels = [
        source_label(SourceCondition(source=source))
        for source in (
            TmdbCollectionSource(collection_id=10),
            TmdbListSource(list_ids=[3]),
            TmdbChartSource(chart=TmdbChart.POPULAR, limit=5),
            RadarrTagSource(tags=["4k"]),
            SonarrTagSource(tags=["anime"]),
        )
    ]
    assert [label.rpartition(":")[2] for label in labels] == [
        "10",
        "3",
        "5",
        "4k",
        "anime",
    ]


async def test_labels_bind_a_smart_collection_to_overture_on_plex_alone(
    manager: Manager, keyed_config: Settings, database: Database
) -> None:
    """Jellyfin keeps no smart collections, so a list there leaves no label."""
    identity = await create(manager)
    both = await with_jellyfin(manager, keyed_config)
    async with database.write_session() as session:
        row = await session.get_one(MediaCollection, identity)
        assert row.rule is not None
        row.rule.smart = True
        row.libraries[0].criteria = where(
            FilterField.YEAR, FilterOperator.GTE, 2000
        ).model_dump(mode="json")
        session.add(
            CollectionLibrary(
                collection_id=identity,
                server_id=2,
                library_id="2:movies",
                media_type=MediaType.MOVIE,
                criteria=titles(11).model_dump(mode="json"),
            )
        )

    detail = await both.service.adoption.orphan(identity)

    assert detail.rule is None
