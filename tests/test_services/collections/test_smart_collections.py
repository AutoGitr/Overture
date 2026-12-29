"""Smart collections: Plex's filters, and the labels standing in for what it lacks."""

lazy import pytest

lazy from overture.config import Settings
lazy from overture.db.models.media_collection import MediaCollection
lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.session import Database
lazy from overture.domain import (
    CollectionFiltering,
    CollectionKind,
    CollectionOrder,
    FilterField,
    FilterOperator,
    TmdbChart,
    TmdbPersonRole,
)
lazy from overture.repositories.copies import CopyRepository
lazy from overture.schemas.collections import (
    CollectionMembersUpdate,
    CollectionRuleWrite,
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
    server_copy,
    spanning_rule,
    titles,
)
lazy from tests.helpers.collection_workflows import (
    chosen,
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
lazy from tests.helpers.term_helpers import assign


async def test_smart_collections_label_sources_and_filter_by_plex_keys(
    manager: Manager,
) -> None:
    requested = SourceCondition(source=MdblistSource(identifiers=["user/requests"]))
    label = requested.label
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
    label = japanese.label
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
    labels = {listed.label, named.label}
    manager.provider.choices = {"label": [(label, label) for label in labels]}
    # Plex replaces an item's labels, so one Overture did not set is sent along.
    labels.add("Mine")
    manager.provider.labels["m0"] = {"Mine"}
    async with manager.database.write_session() as session:
        await CopyRepository(session).relabel(
            "1:movies", manager.ids, "Mine", {manager.ids[0]}
        )

    await created(
        manager,
        library_rule(FilterGroup(conditions=[listed, named]), smart=True),
    )

    assert manager.provider.labels["m0"] >= labels
    assert set((await stored_labels(manager))["m0"]) >= labels


async def test_a_sync_changes_each_label_beside_those_already_right(
    manager: Manager,
) -> None:
    listed = SourceCondition(source=MdblistSource(identifiers=["user/requests"]))
    first, second = (
        FieldCondition(field=FilterField.TMDB_ID, value=value) for value in ("11", "12")
    )

    def either(*conditions: FieldCondition | SourceCondition) -> CollectionRuleWrite:
        return library_rule(
            FilterGroup(mode="any", conditions=list(conditions)), smart=True
        )

    identity = (await created(manager, either(listed))).id
    assert manager.provider.labels == {"m0": {listed.label}, "m1": {listed.label}}

    # The first label is where it belongs, and the second is still set.
    await edit(manager, identity, rule=either(listed, first))
    await manager.service.rules.sync(identity)
    assert manager.provider.labels["m0"] == {listed.label, first.label}

    # A label taken off a title does not come back with the next one it gets.
    manager.lists.ids = [13]
    await edit(manager, identity, rule=either(listed, second))
    await manager.service.rules.sync(identity)
    assert manager.provider.labels == {
        "m0": set(),
        "m1": {second.label},
        "m2": {listed.label},
    }


async def test_a_label_of_a_list_left_out_marks_the_titles_on_it(
    manager: Manager,
) -> None:
    left_out = SourceCondition(
        source=MdblistSource(identifiers=["user/requests"]),
        operator=FilterOperator.IS_NOT,
    )
    manager.provider.choices = {"label": [("5", left_out.label)]}

    await created(manager, library_rule(FilterGroup(conditions=[left_out]), smart=True))

    assert manager.provider.synced_labels == [(left_out.label, ["m0", "m1"], [])]
    assert manager.provider.smart_filters["1"].endswith("label%21=5")


async def test_a_smart_collection_of_shows_tests_what_their_episodes_hold(
    manager: Manager,
) -> None:
    manager.provider.choices = {"episode.audioLanguage": [("sv", "Swedish")]}

    await created(
        manager,
        library_rule(
            where(FilterField.AUDIO_LANGUAGE, FilterOperator.IS, "Swedish"),
            "1:shows",
            smart=True,
        ),
    )

    assert manager.provider.smart_filters["1"].endswith("episode.audioLanguage=sv")


async def test_a_label_goes_with_the_criteria_it_was_for(manager: Manager) -> None:
    named = where(FilterField.TMDB_ID, FilterOperator.IS, "11")
    identity = (await created(manager, library_rule(named, smart=True))).id
    assert manager.provider.labels["m0"]

    action = where(FilterField.GENRE, FilterOperator.IS, "Action")
    await edit(manager, identity, rule=library_rule(action, smart=True))
    await manager.service.rules.sync(identity)

    assert manager.provider.labels["m0"] == set()


async def test_unused_labels_go_whatever_kept_them_until_then(
    manager: Manager, database: Database
) -> None:
    """A label goes at the first sync that can take it, in Plex's own spelling."""
    named = where(FilterField.TMDB_ID, FilterOperator.IS, "11")
    label = named.field_conditions()[0].label
    manager.provider.choices = {"label": [("7", label)]}
    identity = (await created(manager, library_rule(named, smart=True))).id
    # Neither of these filters on Plex, so neither keeps the label.
    await created(manager, library_rule(named), title="Same rule")
    await created(manager, chosen(manager, manager.ids[:1]), title="Hand-picked")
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
    label = named.field_conditions()[0].label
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
    label = named.field_conditions()[0].label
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


async def test_a_smart_collection_tests_a_collection_by_the_index_plex_keys_it_by(
    manager: Manager,
) -> None:
    held = await create(manager, [manager.ids[0]])
    rating_key = (await manager.service.reader.get(held)).copies[0].server_item_id or ""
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
    # Plex lists one of these genres; the second movie alone holds the other.
    japanese = FieldCondition(field=FilterField.ORIGINAL_LANGUAGE, value="ja")
    manager.provider.choices = {
        "genre": [("11", "Drama")],
        "label": [("7", japanese.label)],
    }
    manager.provider.item_choices = {("m1", "genre"): [("12", "Western")]}
    async with manager.database.write_session() as session:
        await assign(
            session,
            await session.get_one(MediaItem, manager.ids[1]),
            genre=["Western"],
        )
    await created(
        manager,
        library_rule(
            FilterGroup(
                conditions=[
                    japanese,
                    FieldCondition(
                        field=FilterField.YEAR,
                        operator=FilterOperator.GTE,
                        value=2000,
                    ),
                    FieldCondition(field=FilterField.GENRE, value="Drama"),
                    FieldCondition(field=FilterField.GENRE, value="Western"),
                ]
            ),
            smart=True,
        ),
    )
    assert manager.provider.smart_filters["1"].endswith(
        "label=7&and=1&year%3E=2000&and=1&genre=11&and=1&genre=12"
    )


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


@pytest.mark.parametrize(
    ("source", "label"),
    [
        (
            TmdbPersonSource(person_id=5292, roles=[TmdbPersonRole.DIRECTOR]),
            "tmdb_person:5292:director",
        ),
        (MdblistSource(identifiers=["user/list"]), "mdblist:user/list"),
        (TmdbCollectionSource(collection_id=10), "tmdb_collection:10"),
        (TmdbListSource(list_ids=[3]), "tmdb_list:3"),
        (TmdbChartSource(chart=TmdbChart.POPULAR, limit=5), "tmdb_chart:popular:5"),
        (RadarrTagSource(tags=["4k"]), "radarr_tag:4k"),
        (SonarrTagSource(tags=["anime"]), "sonarr_tag:anime"),
    ],
)
def test_a_label_names_a_source_of_one_thing_by_it(
    source: CollectionSource, label: str
) -> None:
    assert SourceCondition(source=source).label == f"overture:{label}"


def test_a_label_of_several_things_stays_the_same_for_them() -> None:
    first, again = (
        SourceCondition(source=TmdbItemSource(tmdb_ids=[1, 2])).label for _ in range(2)
    )
    assert first == again
    assert first.startswith("overture:tmdb_item:")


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
        row.copies.append(server_copy("2:movies", criteria=titles(11)))
        session.add(row)

    detail = await both.service.adoption.orphan(identity)

    assert detail.rule is None
