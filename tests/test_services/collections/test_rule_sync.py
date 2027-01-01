"""What a collection's sync makes its members, and when it holds back."""

lazy import asyncio
lazy from datetime import UTC, datetime
lazy from unittest.mock import AsyncMock

lazy import pytest
lazy from pydantic import SecretStr
lazy from sqlmodel import col, select

lazy from overture.config import Settings
lazy from overture.db.models.media_item import MediaItemCopy
lazy from overture.db.session import Database
lazy from overture.domain import (
    CollectionOrder,
    FilterField,
    FilterOperator,
    MediaType,
    SyncMode,
    TmdbChart,
    TmdbPersonRole,
)
lazy from overture.repositories.collection_items import CollectionItemRepository
lazy from overture.schemas.collections import (
    CollectionLibraryCriteria,
    CollectionMembersUpdate,
)
lazy from overture.schemas.criteria import (
    FieldCondition,
    FilterGroup,
    MdblistSource,
    RadarrTagSource,
    SonarrTagSource,
    SourceCondition,
    TmdbCollectionSource,
    TmdbItemSource,
    TmdbListSource,
    TmdbPersonSource,
)
lazy from overture.services.collection_policy.locks import collection_lock
lazy from overture.services.collections.sources import (
    SourceResolver,
)
lazy from overture.utils.errors import (
    NotFoundError,
    UpstreamError,
)
lazy from overture.utils.time import local_now
lazy from tests.helpers.collection_fakes import (
    FakeArrClient,
    Manager,
    where,
)
lazy from tests.helpers.collection_helpers import (
    behind,
    library_rule,
    sources,
    spanning_rule,
    titles,
)
lazy from tests.helpers.collection_workflows import (
    MOVIE_AND_SHOW,
    POPULAR,
    choose,
    chosen,
    create,
    created,
    edit,
    members,
    save,
    save_group,
    save_settings,
    synced,
)
lazy from tests.helpers.media_servers import (
    served_item,
)
lazy from tests.helpers.sync_helpers import RecordedReport
lazy from tests.helpers.waits import HANG_GUARD


async def test_a_collection_deleted_on_the_server_is_made_again_by_its_own_sync(
    manager: Manager,
) -> None:
    identity = await create(manager)
    [first] = (await manager.service.reader.get(identity)).copies
    assert first.server_item_id is not None
    manager.provider.gone.add(first.server_item_id)

    detail = await synced(manager, identity)

    # The sync makes a new copy rather than writing to the one that is gone.
    assert manager.provider.created == ["Saga", "Saga"]
    [again] = detail.copies
    assert again.server_item_id not in {None, first.server_item_id}
    assert manager.provider.members[again.server_item_id or ""]


async def test_a_stopped_sync_leaves_the_collection_waiting_for_the_next(
    manager: Manager, monkeypatch: pytest.MonkeyPatch
) -> None:
    identity = (await save(manager)).id
    monkeypatch.setattr(
        manager.provider.collections,
        "create",
        AsyncMock(side_effect=asyncio.CancelledError),
    )

    with pytest.raises(asyncio.CancelledError):
        await manager.service.rules.sync(identity)

    detail = await manager.service.reader.get(identity)
    assert (behind(detail), detail.last_rule_sync) == (True, None)


async def test_a_rule_sync_leaves_telling_clients_to_the_run_it_is_part_of(
    manager: Manager,
) -> None:
    identity = (await save(manager)).id
    manager.publisher.events.clear()

    await manager.service.rules.sync(identity)

    assert manager.publisher.events == []


async def test_a_failed_sync_keeps_the_saved_members(manager: Manager) -> None:
    identity = await create(manager)
    await manager.service.editor.set_members(
        identity,
        CollectionMembersUpdate(
            member_ids=[manager.ids[0]], order_type=CollectionOrder.RELEASE_ASC
        ),
    )
    manager.provider.fail = True
    outcome = await manager.service.rules.sync(identity)
    assert outcome.errors == "Write failed"
    detail = await manager.service.reader.get(identity)
    assert (detail.member_ids, behind(detail)) == ([manager.ids[0]], True)
    assert detail.rule is not None
    assert detail.rule.last_error == "Write failed"
    assert detail.rule.last_synced_at is not None

    # How the last sync ended stays true whatever is saved after it.
    saved = (await edit(manager, identity, rule=chosen(manager))).rule
    assert saved is not None
    assert (saved.last_error, saved.last_synced_at) == (
        "Write failed",
        detail.rule.last_synced_at,
    )


@pytest.mark.parametrize(
    ("global_mode", "override", "expected"),
    [
        (SyncMode.SYNC, None, 2),
        (SyncMode.APPEND, None, 3),
        (SyncMode.APPEND, SyncMode.SYNC, 2),
        (SyncMode.SYNC, SyncMode.APPEND, 3),
    ],
)
async def test_rule_sync_uses_global_defaults_and_nullable_overrides(
    manager: Manager,
    global_mode: SyncMode,
    override: SyncMode | None,
    expected: int,
) -> None:
    identity = await create(manager)
    await save_settings(manager, collection_sync_mode=global_mode)
    await edit(
        manager,
        identity,
        rule=library_rule(
            sources(MdblistSource(identifiers=["person/list"])),
            order_type=CollectionOrder.CUSTOM,
            sync_mode=override,
        ),
    )
    result = await manager.service.rules.sync(identity)
    detail = await manager.service.reader.get(identity)
    assert len(detail.member_ids) == expected
    assert sum(change.removed for change in result.changes) == 3 - expected
    assert detail.rule is not None
    assert detail.rule.last_synced_at is not None
    assert manager.provider.members["1"] == (
        ["m1", "m0"] if expected == 2 else ["m1", "m0", "m2"]
    )


@pytest.mark.parametrize(("minimum", "held_back"), [(3, False), (4, True)])
async def test_the_minimum_counts_what_append_keeps(
    manager: Manager, *, minimum: int, held_back: bool
) -> None:
    """The list adds two titles to a collection holding three."""
    identity = await create(manager)
    await save_settings(
        manager, collection_sync_mode=SyncMode.APPEND, collection_minimum_items=minimum
    )
    await edit(
        manager,
        identity,
        rule=library_rule(sources(MdblistSource(identifiers=["person/list"]))),
    )

    result = await manager.service.rules.sync(identity)

    assert result.skipped is held_back


async def test_a_library_not_on_the_server_yet_adds_nothing_to_what_append_keeps(
    manager: Manager,
) -> None:
    identity = await create(manager, manager.ids[:1])
    await save_settings(
        manager, collection_sync_mode=SyncMode.APPEND, collection_minimum_items=3
    )
    await edit(manager, identity, rule=MOVIE_AND_SHOW)

    result = await manager.service.rules.sync(identity)

    assert result.held_back == (
        "2 of the 3 titles its minimum needs; left on the servers as it is"
    )


async def test_a_limit_keeps_the_first_members_in_the_chosen_order(
    manager: Manager,
) -> None:
    detail = await created(
        manager,
        library_rule(
            where(FilterField.GENRE, FilterOperator.IS, "Action"),
            order_type=CollectionOrder.RELEASE_DESC,
            limit=2,
        ),
    )

    newest = [manager.ids[2], manager.ids[1]]
    assert detail.member_ids == newest
    assert manager.provider.members["1"] == ["m2", "m1"]
    assert manager.provider.member_orders["1"] is CollectionOrder.RELEASE_DESC
    # What nothing was chosen for is the server's to fill in.
    sent = manager.provider.sent["1"]
    assert (sent.summary, sent.sort_title) == ("", "")


@pytest.mark.parametrize("delete", [False, True])
async def test_below_minimum_keeps_or_withholds_collection(
    manager: Manager, *, delete: bool
) -> None:
    identity = await create(manager)
    await save_settings(
        manager, collection_minimum_items=3, collection_delete_below_minimum=delete
    )
    await edit(
        manager,
        identity,
        title="Renamed",
        rule=library_rule(sources(MdblistSource(identifiers=["42"]))),
    )
    result = await manager.service.rules.sync(identity)
    # Neither sends the server anything else that was changed.
    assert manager.provider.sent["1"].title == "Saga"
    assert result.withheld is delete
    assert result.skipped is not delete
    # Overture keeps the collection either way; only its server copy goes.
    detail = await manager.service.reader.get(identity)
    assert detail.withheld is delete
    needs = "2 of the 3 titles its minimum needs"
    if delete:
        [change] = result.changes
        assert change.deleted == needs
    else:
        assert needs in (result.held_back or "")
        assert len(detail.member_ids) == 3


async def test_failed_source_preserves_members_and_records_safe_error(
    manager: Manager,
) -> None:
    identity = await create(manager)
    await edit(
        manager, identity, rule=library_rule(sources(MdblistSource(identifiers=["42"])))
    )
    manager.lists.failure = True
    with pytest.raises(UpstreamError, match="Source unavailable"):
        await manager.service.rules.sync(identity)
    detail = await manager.service.reader.get(identity)
    assert len(detail.member_ids) == 3
    assert detail.rule
    assert detail.rule.last_error == "Source unavailable"


async def test_tmdb_and_intersected_filters_resolve_only_library_members(
    manager: Manager,
) -> None:
    identity = await create(manager)
    await edit(
        manager,
        identity,
        rule=library_rule(sources(TmdbCollectionSource(collection_id=10))),
    )
    await manager.service.rules.sync(identity)
    assert manager.provider.members["1"] == ["m0", "m1"]
    manager.tmdb.found = False
    with pytest.raises(NotFoundError, match="membership was kept"):
        await manager.service.rules.sync(identity)
    await edit(
        manager,
        identity,
        rule=library_rule(
            FilterGroup(
                conditions=[
                    FieldCondition(
                        field=FilterField.DECADE, operator=FilterOperator.IS, value=2000
                    ),
                    FieldCondition(
                        field=FilterField.STUDIO,
                        operator=FilterOperator.IS,
                        value="studio",
                    ),
                    FieldCondition(
                        field=FilterField.GENRE,
                        operator=FilterOperator.IS,
                        value="action",
                    ),
                ],
            )
        ),
    )
    await manager.service.rules.sync(identity)
    assert manager.provider.members["1"] == ["m1", "m2"]


async def test_closing_the_service_closes_its_source_clients(
    manager: Manager,
) -> None:
    await manager.service.close()
    assert manager.lists.closed


async def test_append_keeps_new_server_members_and_counts_them_for_minimum(
    manager: Manager,
) -> None:
    identity = await create(manager, manager.ids[:2])
    manager.provider.members["1"].extend(["m2", "unimported"])
    await save_settings(
        manager, collection_minimum_items=4, collection_delete_below_minimum=True
    )
    await edit(
        manager,
        identity,
        rule=library_rule(
            sources(MdblistSource(identifiers=["42"])),
            order_type=CollectionOrder.CUSTOM,
            sync_mode=SyncMode.APPEND,
        ),
    )
    result = await manager.service.rules.sync(identity)
    assert not result.skipped
    assert not result.withheld
    assert manager.provider.members["1"] == ["m1", "m0", "m2", "unimported"]
    assert manager.provider.member_orders["1"] is CollectionOrder.CUSTOM
    detail = await manager.service.reader.get(identity)
    assert detail.child_count == 4
    assert len(detail.member_ids) == 3


async def test_append_keeps_a_member_removed_on_the_server_off_after_a_rename(
    manager: Manager,
) -> None:
    identity = await create(manager)
    manager.provider.members["1"] = ["m0", "m1"]
    await edit(
        manager,
        identity,
        rule=library_rule(
            sources(MdblistSource(identifiers=["42"])),
            order_type=CollectionOrder.CUSTOM,
            sync_mode=SyncMode.APPEND,
        ),
    )
    await edit(manager, identity, title="Renamed")
    await manager.service.rules.sync(identity)
    assert manager.provider.members["1"] == ["m1", "m0"]
    assert (await manager.service.reader.get(identity)).child_count == 2


async def test_composable_builders_and_person_biography_summary(
    manager: Manager,
) -> None:
    await save_group(
        manager, "Directors", summary_format="Famous director. {source_summary}"
    )
    detail = await created(
        manager,
        library_rule(
            sources(
                TmdbPersonSource(
                    person_id=500,
                    roles=[TmdbPersonRole.DIRECTOR],
                ),
                TmdbItemSource(tmdb_ids=[12]),
            ),
            order_type=CollectionOrder.CUSTOM,
        ),
        title="Director Spotlight",
        group="Directors",
    )
    assert [m.tmdb_id for m in await members(manager, detail)] == [11, 13, 12]
    assert detail.summary == "Famous director. Person biography"
    assert manager.provider.sent["1"].summary == "Famous director. Person biography"


async def test_a_collection_saved_out_of_its_season_is_not_made_on_the_server(
    manager: Manager,
) -> None:
    saved = await save(
        manager,
        library_rule(
            titles(11, 12),
            delete_when_inactive=True,
            active_start_mmdd="01-01",
            active_end_mmdd="01-02",
        ),
        title="Holiday",
    )
    outcome = await manager.service.rules.sync(saved.id)
    assert "out of season" in (outcome.held_back or "")
    assert (await manager.service.reader.get(saved.id)).withheld
    assert manager.provider.created == []


async def test_a_collections_own_when_inactive_decides_whether_it_leaves(
    manager: Manager,
) -> None:
    """What its page saves wins over the global default, which takes it off."""
    detail = await created(
        manager,
        library_rule(
            titles(11, 12), active_start_mmdd="01-01", active_end_mmdd="12-31"
        ),
    )
    for leaves in (False, True):
        saved = await choose(
            manager,
            detail.id,
            title="Holiday",
            active_end_mmdd="01-02",
            delete_when_inactive=leaves,
        )
        assert saved.rule is not None
        assert saved.rule.delete_when_inactive is leaves
        outcome = await manager.service.rules.sync(detail.id)
        assert outcome.skipped is not leaves
        assert ("out of season" in (outcome.held_back or "")) is not leaves
        # What a sync leaves as it is keeps the title it had, too.
        assert manager.provider.sent["1"].title == "Saga"
        kept = await manager.service.reader.get(detail.id)
        assert (kept.withheld, kept.child_count) == (leaves, 0 if leaves else 2)


async def test_radarr_and_sonarr_tag_builder_sync(manager: Manager) -> None:
    # RadarrTagSource sync
    radarr_col = await created(
        manager, library_rule(sources(RadarrTagSource(tags=["4k"]))), title="4K Movies"
    )
    assert radarr_col.child_count == 2
    res = await manager.service.rules.sync(radarr_col.id)
    assert [change.added for change in res.changes] == [0]

    # SonarrTagSource sync
    sonarr_col = await created(
        manager,
        library_rule(
            sources(SonarrTagSource(tags=["anime"])), "1:shows", minimum_items=1
        ),
        title="Anime Shows",
    )
    assert sonarr_col.child_count == 1
    show_res = await manager.service.rules.sync(sonarr_col.id)
    assert [change.added for change in show_res.changes] == [0]


async def test_a_list_is_read_for_what_the_library_holds(manager: Manager) -> None:
    listed = sources(MdblistSource(identifiers=["user/requests"]))

    await created(manager, library_rule(listed), title="Movies")
    await created(manager, library_rule(listed, "1:shows"), title="Shows")

    assert manager.lists.media_types == [MediaType.MOVIE, MediaType.SHOW]


async def test_a_sync_that_fails_midway_keeps_its_copy_for_the_next(
    manager: Manager,
) -> None:
    saved = await save(manager, title="Half made")
    manager.provider.rejected_updates.add("1")
    await manager.service.rules.sync(saved.id)
    assert behind(await manager.service.reader.get(saved.id))
    manager.provider.rejected_updates.clear()
    detail = await synced(manager, saved.id)
    assert (manager.provider.created, manager.provider.deleted) == (["Half made"], [])
    assert ([copy.server_item_id for copy in detail.copies], behind(detail)) == (
        ["1"],
        False,
    )


async def test_a_collection_below_its_minimum_waits_in_overture_for_the_server(
    manager: Manager,
) -> None:
    detail = await created(
        manager,
        library_rule(
            where(FilterField.TITLE, FilterOperator.IS, "No title has this name")
        ),
    )
    assert detail.withheld
    assert manager.provider.created == []
    # Once it has enough members, its sync creates it on the server.
    await edit(
        manager,
        detail.id,
        rule=library_rule(sources(MdblistSource(identifiers=["42"]))),
    )
    result = await manager.service.rules.sync(detail.id)
    assert not result.skipped
    assert not result.withheld
    assert not (await manager.service.reader.get(detail.id)).withheld


async def test_tmdb_lists_merge_in_order_and_failures_keep_members(
    manager: Manager,
) -> None:
    detail = await created(
        manager,
        library_rule(
            sources(TmdbListSource(list_ids=[1, 2])), order_type=CollectionOrder.CUSTOM
        ),
        title="Lists",
    )
    assert [item.tmdb_id for item in await members(manager, detail)] == [13, 11, 12]
    manager.tmdb.error = ValueError("List temporarily unavailable")
    with pytest.raises(ValueError, match="temporarily unavailable"):
        await manager.service.rules.sync(detail.id)
    refreshed = await manager.service.reader.get(detail.id)
    assert [item.tmdb_id for item in await members(manager, refreshed)] == [13, 11, 12]


async def test_append_sync_sends_members_chosen_since_the_last_sync(
    manager: Manager,
) -> None:
    saved = await created(
        manager, library_rule(titles(11), sync_mode=SyncMode.APPEND), title="Append"
    )
    picked = [*saved.member_ids, manager.ids[2]]
    await manager.service.editor.set_members(
        saved.id,
        CollectionMembersUpdate(member_ids=picked, order_type=CollectionOrder.CUSTOM),
    )
    detail = await synced(manager, saved.id)
    assert {member.id for member in await members(manager, detail)} == set(picked)
    assert not behind(detail)


async def test_members_chosen_by_hand_are_added_only_where_they_were_not_sent(
    manager: Manager,
) -> None:
    saved = await save(
        manager,
        spanning_rule(
            {"1:movies": titles(11), "1:shows": titles(11)}, sync_mode=SyncMode.APPEND
        ),
    )
    async with manager.database.read_session() as session:
        shows = await CollectionItemRepository(session).library_items(
            MediaType.SHOW, "1:shows"
        )
    picked = [*manager.ids[:2], *(show.id for show in shows)]
    await manager.service.editor.set_members(
        saved.id,
        CollectionMembersUpdate(member_ids=picked, order_type=CollectionOrder.CUSTOM),
    )
    manager.provider.refused_libraries = {"1:shows"}
    await manager.service.rules.sync(saved.id)
    assert manager.provider.members == {"1": ["m0", "m1"]}

    # Someone takes a title out of the copy that was sent them.
    manager.provider.members["1"] = ["m0"]
    manager.provider.refused_libraries = set()
    await manager.service.rules.sync(saved.id)

    assert manager.provider.members == {"1": ["m0"], "2": ["s1"]}


async def test_a_day_starts_when_it_does_on_overtures_clock(
    manager: Manager, keyed_config: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A UTC afternoon is the next day in Tokyo, for seasons and dates alike."""
    monkeypatch.setattr(keyed_config, "TZ", "Asia/Tokyo")
    monkeypatch.setattr(
        "overture.utils.time.utc_now",
        lambda: datetime(2026, 12, 31, 15, 30, tzinfo=UTC),
    )
    monkeypatch.setattr("overture.services.collections.rule_sync.local_now", local_now)
    async with manager.database.write_session() as session:
        copies = await session.exec(
            select(MediaItemCopy).order_by(col(MediaItemCopy.server_item_id))
        )
        for copy, hour in zip(copies, (14, 15), strict=False):
            copy.added_at = datetime(2026, 12, 31, hour, 15, tzinfo=UTC)
            session.add(copy)

    detail = await created(
        manager,
        library_rule(
            where(FilterField.ADDED, FilterOperator.AFTER, "2026-12-31"),
            delete_when_inactive=True,
            active_start_mmdd="01-01",
            active_end_mmdd="01-02",
        ),
    )

    assert not detail.withheld
    assert detail.member_ids == [manager.ids[1]]


async def test_a_sync_waits_for_what_else_changes_the_collection(
    manager: Manager,
) -> None:
    saved = await save(manager)

    async with manager.asset_locks.acquire(collection_lock(saved.id)):
        syncing = asyncio.create_task(manager.service.rules.sync(saved.id))
        done, _ = await asyncio.wait({syncing}, timeout=0.2)
        assert not done
        assert manager.provider.created == []
    async with asyncio.timeout(HANG_GUARD):
        await syncing


async def test_a_chart_keeps_its_order_for_its_region(manager: Manager) -> None:
    detail = await created(
        manager,
        library_rule(POPULAR, order_type=CollectionOrder.CUSTOM),
        title="Popular",
    )
    assert [member.title for member in await members(manager, detail)] == [
        "Manual",
        "Second",
    ]
    assert manager.tmdb.chart_requests == [(TmdbChart.POPULAR, 3, "US")]


async def test_source_summary_follows_the_first_list(manager: Manager) -> None:
    detail = await created(
        manager,
        library_rule(
            sources(TmdbListSource(list_ids=[1])),
            summary_format="From TMDB: {source_summary}",
        ),
        title="Listed",
    )
    assert detail.summary == "From TMDB: List 1"

    edited = await edit(manager, detail.id, rule=library_rule(titles(11)))
    assert edited.rule is not None
    assert edited.rule.source_summary is None


async def test_a_catch_all_collection_holds_what_no_other_collection_does(
    manager: Manager,
) -> None:
    await create(manager, [manager.ids[0]])
    collectionless = where(FilterField.IN_COLLECTION, FilterOperator.IS, False)
    catch_all = await created(
        manager, library_rule(collectionless), title="Everything else"
    )
    assert catch_all.member_ids == manager.ids[1:]

    # Its own members never count as held elsewhere, so a sync keeps them.
    result = await manager.service.rules.sync(catch_all.id)
    detail = await manager.service.reader.get(catch_all.id)
    assert detail.member_ids == manager.ids[1:]
    assert result.held_back is None


async def test_a_collection_condition_follows_the_collection_through_a_rename(
    manager: Manager,
) -> None:
    held = await create(manager, [manager.ids[0]])
    in_saga = where(FilterField.COLLECTION, FilterOperator.IS, str(held))
    following = await created(manager, library_rule(in_saga), title="Saga picks")
    assert following.member_ids == [manager.ids[0]]

    await edit(manager, held, title="Renamed")
    await manager.service.rules.sync(following.id)

    detail = await manager.service.reader.get(following.id)
    assert detail.member_ids == [manager.ids[0]]


async def test_chosen_collections_sync_alone(manager: Manager) -> None:
    rule = library_rule(titles(11))
    chosen_one = await save(manager, rule, title="Chosen")
    await save(manager, rule, title="Left")

    result = RecordedReport()
    await manager.service.groups.sync_collections([chosen_one.id, 999], result)

    assert result.lines == ["[Plex] Added Chosen - created in Movies with 1 title"]
    assert manager.provider.created == ["Chosen"]


async def test_a_sync_logs_what_it_did_to_each_server_collection(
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
    starts = where(FilterField.TITLE, FilterOperator.STARTS_WITH, "S")
    detail = await save(
        manager,
        spanning_rule(dict.fromkeys(("1:movies", "1:extra"), starts), minimum_items=1),
        title="Esses",
    )
    first = RecordedReport()
    await manager.service.groups.sync_collections([detail.id], first)
    again = RecordedReport()
    await manager.service.groups.sync_collections([detail.id], again)
    await edit(manager, detail.id, rule=library_rule(starts, minimum_items=1))
    unticked = RecordedReport()
    await manager.service.groups.sync_collections([detail.id], unticked)

    assert first.lines == [
        "[Plex] Added Esses - created in Movies with 1 title",
        "[Plex] Added Esses - created in Extra movies with 1 title",
    ]
    assert again.lines == [
        "[Plex] Unchanged Esses - holds the same 1 title in Movies",
        "[Plex] Unchanged Esses - holds the same 1 title in Extra movies",
    ]
    assert unticked.lines == [
        (
            "[Plex] Removed Esses - deleted from Extra movies: "
            "the collection no longer spans that library"
        ),
        "[Plex] Unchanged Esses - holds the same 1 title in Movies",
    ]


async def test_the_summary_is_the_first_list_the_criteria_include(
    manager: Manager, keyed_config: Settings
) -> None:
    resolver = SourceResolver(
        database=manager.database,
        tmdb=manager.tmdb,
        mdblist=manager.lists,
        radarr=manager.radarr,
        sonarr=FakeArrClient(2, "anime"),
        app_config=keyed_config,
    )
    criteria = FilterGroup(
        conditions=[
            SourceCondition(
                source=TmdbCollectionSource(collection_id=10),
                operator=FilterOperator.IS_NOT,
            ),
            SourceCondition(source=TmdbListSource(list_ids=[3])),
        ]
    )

    summary = await resolver.summary(
        [CollectionLibraryCriteria(library_id="1:movies", criteria=criteria)]
    )

    assert summary == "List 3"
    keyed_config.TMDB_READ_ACCESS_TOKEN = SecretStr("")
    assert await resolver.tmdb_keywords("christmas") == ()
