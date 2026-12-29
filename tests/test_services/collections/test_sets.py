"""Collection sets: a collection for each value of a dimension."""

lazy from unittest.mock import AsyncMock

lazy import pytest

lazy from overture.config import Settings
lazy from overture.db.models.collection_group import CollectionGroup
lazy from overture.db.models.media_collection import MediaCollection
lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.session import Database
lazy from overture.domain import (
    CollectionOrder,
    FilterField,
    FilterOperator,
    JobOutcome,
    MediaType,
    SetDimension,
    SyncMode,
)
lazy from overture.integrations.tmdb_wire import (
    CollectionAnswer,
)
lazy from overture.schemas.collections import (
    CollectionGenerator,
    CollectionGroupPolicy,
    CustomSetValue,
    SetValueAlias,
)
lazy from overture.schemas.criteria import (
    FilterGroup,
    TmdbCollectionSource,
)
lazy from overture.services.collection_policy.locks import collection_lock
lazy from overture.services.collections.sources import SourceResolver
lazy from overture.utils.errors import (
    ConflictError,
    InvalidRequestError,
)
lazy from tests.helpers.collection_fakes import (
    Manager,
    beside,
    where,
)
lazy from tests.helpers.collection_helpers import (
    library_rule,
    sources,
    titles,
)
lazy from tests.helpers.collection_workflows import (
    DECADES,
    RefusedError,
    add_set,
    choose,
    created,
    delete_group,
    edit,
    errors,
    group_sync,
    members,
    movie_set,
    preview_set,
    rewriting,
    save,
    save_group,
    stored,
)
lazy from tests.helpers.media_servers import (
    served_item,
)
lazy from tests.helpers.sync_helpers import RecordedReport
lazy from tests.helpers.term_helpers import assign
lazy from tests.helpers.waits import waits_for


async def test_a_new_set_never_replaces_another_and_names_taken_titles(
    manager: Manager,
) -> None:
    decades = DECADES
    taken = await created(manager, title="1990s")

    preview = await preview_set(manager, decades, group="Decades")
    assert [(entry.title, entry.title_taken_by) for entry in preview] == [
        ("1990s", taken.id),
        ("2000s", None),
    ]

    await add_set(manager, "Decades", generator=decades)
    assert [
        (found.name, found.set and (found.set.dimension, found.set.library_ids))
        for found in await manager.service.groups.read_all()
    ] == [
        ("Decades", (SetDimension.DECADE, ["1:movies"])),
        ("Films", None),
    ]
    with pytest.raises(RefusedError, match="already splits by Decades"):
        await add_set(manager, "Decades", generator=decades)
    await save_group(
        manager,
        "Decades",
        generator=decades.model_copy(update={"title_format": "{value}"}),
    )


async def test_a_new_set_keeps_the_defaults_its_group_has(manager: Manager) -> None:
    await save_group(
        manager,
        "Decades",
        minimum_items=2,
        visible_home=True,
        separator=True,
        sort_title_format="{group} {title}",
    )

    await add_set(manager, "Decades", minimum_items=1, generator=DECADES)

    saved = await manager.service.groups.policy("Decades")
    assert (saved.minimum_items, saved.visible_home) == (1, True)
    assert (saved.separator, saved.sort_title_format) == (True, "{group} {title}")
    assert saved.generator == DECADES
    # Any other save replaces what the group has.
    await save_group(manager, "Decades", generator=DECADES)
    assert (await manager.service.groups.policy("Decades")).visible_home is None


async def test_set_collections_leave_only_with_their_set(manager: Manager) -> None:
    decades = DECADES
    await save_group(manager, "Decades", minimum_items=1, generator=decades)
    first, _ = (await group_sync(manager, "Decades"))[1]
    for remove in (
        manager.service.editor.delete(first),
        manager.service.adoption.orphan(first),
    ):
        with pytest.raises(ConflictError, match="set made it"):
            await remove

    result = await delete_group(manager, "Decades", collections="orphan")

    assert not result.errors
    detail = await manager.service.reader.get(first)
    assert (detail.managed, detail.collection_group, detail.generated_value) == (
        False,
        None,
        None,
    )


async def test_removing_a_set_keeps_its_collections_as_ordinary_members(
    manager: Manager,
) -> None:
    decades = DECADES
    await save_group(manager, "Decades", minimum_items=1, generator=decades)
    first, _ = (await group_sync(manager, "Decades"))[1]
    # The set had stopped selecting it, keeping it off the servers.
    async with rewriting(manager, first) as row:
        row.deselected = True

    await save_group(manager, "Decades", minimum_items=1)
    row = await stored(manager, first)
    assert row is not None
    assert not row.deselected

    assert (await manager.service.groups.policy("Decades")).generator is None
    detail = await manager.service.reader.get(first)
    assert (detail.managed, detail.collection_group, detail.generated_value) == (
        True,
        "Decades",
        None,
    )
    assert detail.rule is not None
    await edit(manager, first, rule=detail.rule)
    await manager.service.editor.delete(first)


async def test_sets_create_update_and_withhold_their_collections(
    manager: Manager,
) -> None:
    decades = DECADES
    preview = await preview_set(manager, decades, group="Decades")
    assert [
        (entry.title, entry.member_count, entry.collection_id) for entry in preview
    ] == [
        ("1990s", 1, None),
        ("2000s", 2, None),
    ]
    await save_group(
        manager,
        "Decades",
        minimum_items=1,
        delete_below_minimum=True,
        sort_title_format="01_{title}",
        generator=decades,
    )
    report, (first, second) = await group_sync(manager, "Decades")
    assert not errors(report)
    detail = await manager.service.reader.get(first)
    assert (detail.title, detail.sort_title, detail.generated_value) == (
        "1990s",
        "01_1990s",
        "1990",
    )
    assert detail.rule is not None
    assert detail.rule.libraries[0].criteria == where(
        FilterField.DECADE, FilterOperator.IS, 1990
    )
    assert [member.title for member in await members(manager, detail)] == ["First"]

    repeated, ids = await group_sync(manager, "Decades")
    assert ids == [first, second]
    assert repeated[JobOutcome.UNCHANGED] == 2

    await save_group(
        manager,
        "Decades",
        minimum_items=1,
        delete_below_minimum=True,
        generator=decades.model_copy(
            update={
                "title_format": "The {value}s",
                "exclude": ["the 1990s"],
            }
        ),
    )
    edited, _ = await group_sync(manager, "Decades")
    assert [line for line in edited.lines if "Removed" in line] == [
        (
            "[Plex] Removed 1990s - deleted from Movies: "
            "its group's set no longer selects it"
        )
    ]
    assert (await manager.service.reader.get(second)).title == "The 2000s"
    # Overture keeps the deselected collection, and its own sync leaves it
    # off the server until the set selects its value again.
    assert (await manager.service.reader.get(first)).withheld
    assert (await manager.service.rules.sync(first)).withheld
    assert (await manager.service.reader.get(first)).withheld
    criteria = where(FilterField.DECADE, FilterOperator.IS, 2000)
    for rule in (
        library_rule(where(FilterField.YEAR, FilterOperator.IS, 1)),
        library_rule(criteria, limit=1),
        library_rule(criteria, smart=True),
    ):
        with pytest.raises(InvalidRequestError, match="edit the set"):
            await edit(manager, second, rule=rule)
    with pytest.raises(InvalidRequestError, match="edit the set"):
        await edit(manager, second, collection_group="Films", title="Renamed")
    # How it is shown is its own to choose, with the set's criteria kept.
    shown = await choose(
        manager,
        second,
        sync_mode=SyncMode.APPEND,
        sort_title_format="~{title}",
    )
    assert shown.rule is not None
    assert (shown.sort_title, shown.rule.sync_mode) == ("~2000s", SyncMode.APPEND)
    with pytest.raises(InvalidRequestError, match="cannot move"):
        await choose(
            manager,
            second,
            collection_group="Films",
            sort_title_format="!{title}",
        )
    assert await manager.service.reader.get(second) == shown
    kept = await preview_set(manager, decades, group="Decades")
    assert [entry.collection_id for entry in kept] == [first, second]
    genres = await preview_set(
        manager,
        CollectionGenerator(dimension=SetDimension.GENRE, library_ids=["1:shows"]),
        minimum_items=2,
    )
    assert [(entry.title, entry.below_minimum) for entry in genres] == [
        ("Animation", True)
    ]


async def test_sets_skip_titles_other_collections_hold(manager: Manager) -> None:
    await created(manager, title="Action")
    await save_group(manager, "Genres", generator=movie_set(SetDimension.GENRE))
    result, ids = await group_sync(manager, "Genres")
    assert ids == []
    assert errors(result) == [
        (
            "Error Action - its group's set could not save it: "
            "One of its libraries already has a collection titled Action"
        )
    ]


async def test_a_franchise_set_gives_each_collection_its_tmdb_summary(
    manager: Manager,
) -> None:
    """Without a summary template, a collection takes its list's description."""
    await save_group(manager, "Franchises", generator=movie_set(SetDimension.FRANCHISE))

    _, [created] = await group_sync(manager, "Franchises")
    detail = await manager.service.reader.get(created)
    assert detail.summary == "Collection overview"
    assert [sent.summary for sent in manager.provider.sent.values()] == [
        "Collection overview"
    ]


async def test_franchise_sets_name_collections_after_tmdb(manager: Manager) -> None:
    await save_group(
        manager,
        "Franchises",
        minimum_items=2,
        sort_title_format="+1_{title}",
        generator=movie_set(SetDimension.FRANCHISE, strip_suffix=" Collection"),
    )
    await group_sync(manager, "Franchises")
    listed = await manager.service.reader.listed()
    assert [
        (row.title, row.collection_group, row.sort_title, row.generated_value)
        for row in listed
    ] == [("Saga", "Franchises", "+1_Saga", "10")]
    assert listed[0].tmdb_collection_id == 10


async def test_a_franchise_that_shrinks_below_the_minimum_stays_in_its_set(
    manager: Manager,
) -> None:
    """The minimum policy decides what becomes of it, not the set."""
    generator = movie_set(SetDimension.FRANCHISE)
    await save_group(manager, "Franchises", minimum_items=2, generator=generator)
    _, [made] = await group_sync(manager, "Franchises")

    await save_group(manager, "Franchises", minimum_items=9, generator=generator)
    report, held = await group_sync(manager, "Franchises")

    assert (errors(report), held) == ([], [made])
    assert not (await stored(manager, made)).deselected


async def test_a_set_moved_to_another_library_takes_its_collections_with_it(
    manager: Manager,
) -> None:
    await save_group(manager, "Decades", minimum_items=1, generator=DECADES)
    await group_sync(manager, "Decades")
    moved = DECADES.model_copy(update={"library_ids": ["1:extra"]})
    await save_group(manager, "Decades", minimum_items=1, generator=moved)

    # A run of the library the set covers now, not of the one it left.
    await manager.service.groups.sync(
        "Decades", RecordedReport(), library_ids=["1:extra"]
    )

    assert manager.provider.deleted == ["1", "2"]


async def test_a_franchise_too_small_for_its_set_is_not_looked_up(
    manager: Manager, monkeypatch: pytest.MonkeyPatch
) -> None:
    lookup = AsyncMock(return_value="Saga")
    monkeypatch.setattr(SourceResolver, "franchise_name", lookup)
    franchises = movie_set(SetDimension.FRANCHISE)

    assert await preview_set(manager, franchises, minimum_items=4) == []

    lookup.assert_not_awaited()
    assert [
        entry.title for entry in await preview_set(manager, franchises, minimum_items=1)
    ] == ["Saga"]


async def test_franchise_sets_skip_franchises_other_collections_hold(
    manager: Manager,
) -> None:
    await created(
        manager,
        library_rule(sources(TmdbCollectionSource(collection_id=10))),
        title="External Franchise",
        group="OtherGroup",
    )
    generator = movie_set(SetDimension.FRANCHISE)
    await save_group(manager, "Franchises", minimum_items=1, generator=generator)
    _, ids = await group_sync(manager, "Franchises")
    assert ids == []
    assert (await preview_set(manager, generator, group="OtherGroup"))[
        0
    ].title == "Saga"


async def test_a_universe_of_franchises_is_none_of_them_and_leaves_their_set_whole(
    manager: Manager,
) -> None:
    universe = await created(
        manager,
        library_rule(
            sources(
                TmdbCollectionSource(collection_id=10),
                TmdbCollectionSource(collection_id=99),
            )
        ),
        title="Saga Universe",
        group="Universes",
    )
    assert universe.tmdb_collection_id is None
    await save_group(
        manager,
        "Franchises",
        minimum_items=1,
        generator=movie_set(SetDimension.FRANCHISE),
    )
    await group_sync(manager, "Franchises")
    assert [
        (row.title, row.tmdb_collection_id)
        for row in await manager.service.reader.listed()
        if row.collection_group == "Franchises"
    ] == [("Saga", 10)]


async def test_saving_a_set_makes_its_collections_in_overture_before_any_sync(
    manager: Manager,
) -> None:
    await add_set(
        manager,
        "Franchises",
        minimum_items=1,
        generator=movie_set(SetDimension.FRANCHISE),
    )
    [saga] = [
        row
        for row in await manager.service.reader.listed()
        if row.collection_group == "Franchises"
    ]
    # Saved as a collection is: in Overture, for the next sync to send.
    assert (saga.title, saga.withheld) == ("Saga", True)
    assert manager.provider.created == []


async def test_custom_sets_list_their_collections_across_libraries(
    manager: Manager, database: Database
) -> None:
    async with database.write_session() as session:
        session.add(
            served_item(
                media_type=MediaType.MOVIE,
                title="Spare",
                tmdb_id=40,
                server_item_id="x0",
                library_id="1:extra",
            )
        )
    starts = FilterOperator.STARTS_WITH
    generator = CollectionGenerator(
        dimension=SetDimension.CUSTOM,
        library_ids=["1:movies", "1:extra"],
        custom_values=[
            CustomSetValue(
                name="S",
                criteria={MediaType.MOVIE: where(FilterField.TITLE, starts, "S")},
            ),
            CustomSetValue(
                name="F",
                criteria={MediaType.MOVIE: where(FilterField.TITLE, starts, "F")},
            ),
        ],
    )
    preview = await preview_set(manager, generator, minimum_items=1)
    assert [
        (entry.library_id, entry.title, entry.member_count) for entry in preview
    ] == [
        ("1:movies", "S", 1),
        ("1:movies", "F", 1),
        ("1:extra", "S", 1),
        ("1:extra", "F", 0),
    ]
    await save_group(manager, "Letters", minimum_items=1, generator=generator)
    _, ids = await group_sync(manager, "Letters")
    # A value is one collection across the libraries holding it.
    assert len(ids) == 2
    spanning = await manager.service.reader.get(ids[0])
    assert spanning.library_ids == ["1:movies", "1:extra"]


async def test_a_smart_set_takes_only_criteria_plex_can_test(manager: Manager) -> None:
    not_4k = where(FilterField.RESOLUTION, FilterOperator.IS_NOT, "4k")
    by_value = CustomSetValue(name="Others", criteria={MediaType.MOVIE: not_4k})
    for generator in (
        movie_set(SetDimension.DECADE, criteria=not_4k),
        movie_set(SetDimension.CUSTOM, custom_values=[by_value]),
    ):
        # Overture tests what a set that is not smart holds.
        await save_group(manager, "Kept", generator=generator)
        with pytest.raises(InvalidRequestError, match="cannot be tested with is not"):
            await save_group(
                manager,
                "Refused",
                generator=generator.model_copy(update={"smart": True}),
            )
    with pytest.raises(RefusedError, match="cannot be tested with is not"):
        await save(manager, library_rule(not_4k, smart=True))


async def test_aliases_rename_and_merge_values(manager: Manager) -> None:
    generator = movie_set(
        SetDimension.DECADE,
        title_format="{value}s",
        aliases=[SetValueAlias(values=["1990", "2000"], name="Turn of the century")],
    )
    preview = await preview_set(manager, generator, minimum_items=1)
    assert [(entry.value, entry.title, entry.member_count) for entry in preview] == [
        ("1990|2000", "Turn of the century", 3)
    ]


async def test_aliases_merge_franchises_under_a_name_of_their_own(
    manager: Manager, database: Database
) -> None:
    async with database.write_session() as session:
        manual = await session.get_one(MediaItem, manager.ids[2])
        manual.tmdb_collection_id = 20
        session.add(manual)
    # Neither franchise is another collection's once they are merged.
    await created(
        manager, library_rule(sources(TmdbCollectionSource(collection_id=20)))
    )
    merged = movie_set(
        SetDimension.FRANCHISE,
        aliases=[SetValueAlias(values=["10", "20"], name="Both sagas")],
    )
    await save_group(manager, "Franchises", minimum_items=1, generator=merged)

    _, [collection_id] = await group_sync(manager, "Franchises")

    detail = await manager.service.reader.get(collection_id)
    assert (detail.title, detail.generated_value) == ("Both sagas", "10|20")
    assert detail.rule is not None
    assert detail.rule.libraries[0].criteria == FilterGroup(
        groups=[
            sources(
                TmdbCollectionSource(collection_id=10),
                TmdbCollectionSource(collection_id=20),
            )
        ]
    )


async def test_merged_values_can_take_the_name_one_of_them_had(
    manager: Manager,
) -> None:
    await save_group(manager, "Decades", minimum_items=1, generator=DECADES)
    _, [nineties, noughties] = await group_sync(manager, "Decades")
    merged = DECADES.model_copy(
        update={"aliases": [SetValueAlias(values=["1990", "2000"], name="2000s")]}
    )
    await save_group(manager, "Decades", minimum_items=1, generator=merged)

    report, ids = await group_sync(manager, "Decades")

    assert not errors(report)
    [both] = set(ids) - {nineties, noughties}
    assert (await manager.service.reader.get(both)).title == "2000s"
    assert (await manager.service.reader.get(noughties)).withheld
    # The titles it left are free for another group's set too.
    preview = await preview_set(manager, DECADES, group="Years")
    assert [(entry.title, entry.title_taken_by) for entry in preview] == [
        ("1990s", None),
        ("2000s", both),
    ]


async def test_a_set_never_retitles_a_collection_to_a_taken_title(
    manager: Manager,
) -> None:
    await created(manager, title="The 1990s")
    await save_group(manager, "Decades", minimum_items=1, generator=DECADES)
    _, [nineties, noughties] = await group_sync(manager, "Decades")
    retitled = DECADES.model_copy(update={"title_format": "The {value}s"})
    await save_group(manager, "Decades", minimum_items=1, generator=retitled)

    report, _ = await group_sync(manager, "Decades")

    assert errors(report) == [
        (
            "Error The 1990s - its group's set could not save it: "
            "One of its libraries already has a collection titled The 1990s"
        )
    ]
    assert (await manager.service.reader.get(nineties)).title == "1990s"
    assert (await manager.service.reader.get(noughties)).title == "The 2000s"


async def test_a_set_goes_on_past_a_title_too_long_to_save(manager: Manager) -> None:
    long = "L" * 200
    generator = CollectionGenerator(
        dimension=SetDimension.CUSTOM,
        library_ids=["1:movies"],
        title_format="{value} films",
        custom_values=[
            CustomSetValue(name=name, criteria={MediaType.MOVIE: titles(11)})
            for name in (long, "Short")
        ],
    )
    await save_group(manager, "Custom", minimum_items=1, generator=generator)

    report, [short] = await group_sync(manager, "Custom")

    [refused] = errors(report)
    assert refused.startswith(f"Error {long} films - its group's set could not save it")
    assert (await manager.service.reader.get(short)).title == "Short films"


async def test_sets_split_by_audio_language_on_every_server(
    manager: Manager,
    database: Database,
    keyed_config: Settings,
) -> None:
    # Local sync counts audio languages directly on every server, including Jellyfin.
    async with database.write_session() as session:
        for item_id in manager.ids[:2]:
            item = await session.get(MediaItem, item_id)
            assert item is not None
            await assign(session, item, audio_language=["English"])
    local_preview = await preview_set(
        manager, movie_set(SetDimension.AUDIO_LANGUAGE, smart=False), minimum_items=2
    )
    assert [
        (entry.title, entry.member_count, entry.below_minimum)
        for entry in local_preview
    ] == [("English", 2, False)]

    jellyfin = beside(manager, keyed_config)
    jellyfin_dims = {
        entry.dimension: entry
        for entry in jellyfin.service.discovery.capabilities(MediaType.MOVIE).dimensions
    }
    assert SetDimension.AUDIO_LANGUAGE in jellyfin_dims


async def test_every_dimension_previews_with_its_defaults(manager: Manager) -> None:
    capabilities = manager.service.discovery.capabilities(MediaType.MOVIE)
    for entry in capabilities.dimensions:
        if entry.dimension is SetDimension.CUSTOM:
            continue
        # On Plex every dimension makes a smart set too, testing by label
        # what Plex cannot test itself.
        for smart in (False, True):
            generator = movie_set(
                entry.dimension,
                title_format=entry.title_format,
                strip_prefix=entry.strip_prefix,
                strip_suffix=entry.strip_suffix,
                smart=smart,
            )
            await preview_set(manager, generator)


async def test_a_set_changes_the_rules_of_the_collections_it_made(
    manager: Manager,
) -> None:
    policy = CollectionGroupPolicy(minimum_items=1, generator=DECADES)
    await manager.service.groups.save_policy("Decades", policy)
    _, [first, *_] = await group_sync(manager, "Decades")

    await manager.service.groups.save_policy(
        "Decades",
        policy.model_copy(
            update={"generator": DECADES.model_copy(update={"smart": True})}
        ),
    )

    rule = (await manager.service.reader.get(first)).rule
    assert rule is not None
    assert rule.smart


async def test_a_set_says_which_title_was_taken_while_it_ran(
    manager: Manager, monkeypatch: pytest.MonkeyPatch
) -> None:
    franchises = movie_set(SetDimension.FRANCHISE)
    named = manager.tmdb.get_collection

    async def taken_meanwhile(collection_id: int) -> CollectionAnswer | None:
        found = await named(collection_id)
        assert found is not None
        if not await manager.service.reader.listed():
            await save(manager, title=found.title)
        return found

    async with manager.database.write_session() as session:
        session.add(
            CollectionGroup(
                name="Franchises", generator=franchises.model_dump(mode="json")
            )
        )
    monkeypatch.setattr(manager.tmdb, "get_collection", taken_meanwhile)

    report, _ = await group_sync(manager, "Franchises")

    [line] = errors(report)
    assert "Saga - its group's set could not save it" in line


async def test_a_set_deleted_while_it_runs_records_nothing(
    manager: Manager, database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    await save_group(manager, "Franchises", generator=movie_set(SetDimension.FRANCHISE))
    _, [made] = await group_sync(manager, "Franchises")
    async with rewriting(manager, made) as row:
        row.deselected = True
    named = manager.tmdb.get_collection

    async def deleted_meanwhile(collection_id: int) -> CollectionAnswer | None:
        async with database.write_session() as session:
            row = await session.get_one(MediaCollection, made)
            group = row.group
            await session.delete(row)
            await session.flush()
            await session.delete(group)
        return await named(collection_id)

    monkeypatch.setattr(manager.tmdb, "get_collection", deleted_meanwhile)

    _, held = await group_sync(manager, "Franchises")

    assert held == []


async def test_removing_a_set_leaves_the_collections_chosen_beside_it(
    manager: Manager,
) -> None:
    policy = CollectionGroupPolicy(minimum_items=1, generator=DECADES)
    await manager.service.groups.save_policy("Decades", policy)
    added = await save(manager, title="Own", group="Decades")
    before = await manager.service.reader.get(added.id)

    await save_group(manager, "Decades", minimum_items=1)

    assert await manager.service.reader.get(added.id) == before


async def test_a_changed_set_keeps_what_was_chosen_for_one_of_its_collections(
    manager: Manager,
) -> None:
    await save_group(manager, "Decades", minimum_items=1, generator=DECADES)
    _, [first, *_] = await group_sync(manager, "Decades")
    await choose(
        manager, first, visible_home=True, order_type=CollectionOrder.TITLE_ASC
    )
    narrowed = where(FilterField.TITLE, FilterOperator.IS_NOT, "Other")

    changing = save_group(
        manager,
        "Decades",
        minimum_items=1,
        generator=DECADES.model_copy(update={"criteria": narrowed}),
    )
    await waits_for(manager.asset_locks, collection_lock(first), changing)

    rule = (await manager.service.reader.get(first)).rule
    assert rule is not None
    assert narrowed.conditions[0].model_dump_json() in rule.model_dump_json()
    assert (rule.visible_home, rule.order_type) == (True, CollectionOrder.TITLE_ASC)
