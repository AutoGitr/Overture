"""The copies a collection has across libraries and servers."""

lazy import asyncio
lazy from collections import Counter
lazy from dataclasses import replace
lazy from unittest.mock import AsyncMock

lazy import pytest
lazy from sqlmodel import select

lazy from overture.config import Settings
lazy from overture.db.models.media_collection import MediaCollection
lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.models.saved_schedule import SavedSchedule
lazy from overture.db.session import Database
lazy from overture.domain import (
    CollectionFiltering,
    CollectionKind,
    CollectionMode,
    CollectionOrder,
    FilterField,
    FilterOperator,
    MediaType,
    ScheduleKind,
    ServerType,
    SetDimension,
    SyncMode,
)
lazy from overture.media_servers.adapters import (
    CollectionDetails,
    PlacedCollection,
    ServerSection,
)
lazy from overture.media_servers.errors import MediaServerError
lazy from overture.media_servers.registry import ProviderRegistry
lazy from overture.repositories.collections import CollectionRepository
lazy from overture.repositories.libraries import LibraryRepository
lazy from overture.schemas.collections import (
    CollectionLibraryCriteria,
    CollectionMembersUpdate,
    CollectionRequest,
    CollectionRuleWrite,
)
lazy from overture.services.collections.rules import criteria_of
lazy from overture.services.collections.sync_outcome import CopyChange
lazy from overture.services.servers.roster import MediaServerRoster
lazy from overture.utils.errors import InvalidRequestError
lazy from overture.utils.time import utc_now
lazy from tests.helpers.collection_fakes import (
    JellyfinProvider,
    Manager,
    beside,
    where,
)
lazy from tests.helpers.collection_helpers import (
    behind,
    library_rule,
    managing_rule,
    server_copy,
    spanning_rule,
    stored_collection,
    titles,
)
lazy from tests.helpers.collection_workflows import (
    MOVIE_AND_SHOW,
    POPULAR,
    choose,
    chosen,
    create,
    create_unmanaged,
    created,
    edit,
    hold_on_jellyfin,
    members,
    movie_set,
    record_second_server,
    rewriting,
    run_bulk,
    save,
    save_group,
    server_copies,
    span_second_server,
    stored,
    synced,
    with_jellyfin,
)
lazy from tests.helpers.media_servers import (
    TEST_SERVER_ID,
    configure,
    served_item,
)
lazy from tests.helpers.sync_helpers import RecordedReport, make_reconciler


async def test_withholding_keeps_the_copy_a_server_no_longer_configured_holds(
    manager: Manager,
) -> None:
    detail = await created(
        manager,
        library_rule(
            titles(11),
            delete_when_inactive=True,
            active_start_mmdd="01-01",
            active_end_mmdd="12-31",
        ),
        title="Holiday",
    )
    await choose(manager, detail.id, active_start_mmdd="01-01", active_end_mmdd="01-02")
    await span_second_server(manager, detail.id)

    await manager.service.rules.sync(detail.id)

    assert await server_copies(manager, detail.id) == {
        "1:movies": None,
        "2:movies": "away",
    }


async def test_a_deletion_names_every_library_the_server_collection_held(
    manager: Manager, app_config: Settings
) -> None:
    jellyfin = beside(manager, app_config)
    detail = await created(
        jellyfin,
        MOVIE_AND_SHOW.model_copy(update={"delete_when_inactive": True}),
        title="Everything",
    )
    assert len(jellyfin.provider.created) == 1
    await choose(
        jellyfin, detail.id, active_start_mmdd="01-01", active_end_mmdd="01-02"
    )

    outcome = await jellyfin.service.rules.sync(detail.id)

    [change] = outcome.changes
    assert change.deleted is not None
    assert change.library_ids == ("1:movies", "1:shows")


async def test_a_collection_spans_a_plex_library_of_each_type_as_one_collection_each(
    manager: Manager,
) -> None:
    detail = await created(manager, MOVIE_AND_SHOW, title="Everything")

    # Plex keeps a collection in one library, so each holds its own copy.
    assert manager.provider.created == ["Everything", "Everything"]
    assert manager.provider.members == {"1": ["m0"], "2": ["s1"]}
    assert detail.media_types == [MediaType.MOVIE, MediaType.SHOW]
    assert detail.library_ids == ["1:movies", "1:shows"]
    assert {member.title for member in await members(manager, detail)} == {
        "First",
        "Anime Series",
    }
    assert detail.child_count == 2

    await choose(
        manager,
        detail.id,
        summary_format="Both",
    )
    await synced(manager, detail.id)
    assert {
        identity: sent.summary for identity, sent in manager.provider.sent.items()
    } == {"1": "Both", "2": "Both"}
    assert manager.provider.created == ["Everything", "Everything"]

    await manager.service.editor.delete(detail.id)
    assert sorted(manager.provider.deleted) == ["1", "2"]


async def test_a_refused_copy_leaves_the_others_synced_and_placed(
    manager: Manager,
) -> None:
    manager.provider.refused_libraries = {"1:shows"}
    detail = await save(manager, MOVIE_AND_SHOW, title="Everything")

    outcome = await manager.service.rules.sync(detail.id)

    assert [(c.library_ids, c.created, c.error) for c in outcome.changes] == [
        (("1:movies",), True, None),
        (("1:shows",), False, "Create failed"),
    ]
    row = await stored(manager, detail.id)
    # The copy made before the other server refused stays known, so the next
    # sync updates it instead of making a second.
    assert [copy.server_item_id for copy in row.copies] == ["1", None]
    assert behind(await manager.service.reader.get(detail.id))

    manager.provider.refused_libraries = set()
    outcome = await manager.service.rules.sync(detail.id)

    assert outcome.errors is None
    assert manager.provider.created == ["Everything", "Everything"]
    assert manager.provider.members == {"1": ["m0"], "2": ["s1"]}


async def test_each_server_is_sent_everything_it_can_keep(
    manager: Manager, keyed_config: Settings
) -> None:
    both = await with_jellyfin(manager, keyed_config)
    await hold_on_jellyfin(manager, 1, 2)
    action = where(FilterField.GENRE, FilterOperator.IS, "Action")
    manager.provider.selected = ["m0", "m1"]
    saved = await save(
        both,
        spanning_rule(
            {"1:movies": action, "2:movies": action},
            smart=True,
            order_type=CollectionOrder.RELEASE_DESC,
            limit=2,
            summary_format="Both",
            sort_title_format="A {title}",
            collection_mode=CollectionMode.HIDE,
            collection_filtering=CollectionFiltering.USER,
            visible_home=True,
            visible_shared=False,
            visible_library=True,
        ),
    )

    outcome = await both.service.rules.sync(saved.id)

    assert outcome.changes == [
        CopyChange(TEST_SERVER_ID, ("1:movies",), created=True, added=2, held=2),
        CopyChange(2, ("2:movies",), created=True, held=2),
    ]
    detail = await both.service.reader.get(saved.id)
    assert set(detail.member_ids) == set(manager.ids)
    assert manager.provider.created == ["Saga"]
    assert "limit=2" in manager.provider.smart_filters["1"]
    on_plex = CollectionDetails(
        title="Saga",
        summary="Both",
        sort_title="A Saga",
        mode=CollectionMode.HIDE,
        order=CollectionOrder.RELEASE_DESC,
        smart=True,
        visible_home=True,
        visible_shared=False,
        visible_library=True,
        filtering=CollectionFiltering.USER,
        empty=False,
    )
    assert manager.provider.sent == {"1": on_plex}
    # Jellyfin has no smart collections, and orders by release from the oldest.
    in_order = CollectionOrder.RELEASE_ASC
    assert both.provider.sent == {"1": replace(on_plex, order=in_order, smart=False)}
    assert both.provider.member_orders == {"1": in_order}

    manager.provider.selected = ["m1", "new here", "new too"]
    await choose(
        both,
        saved.id,
        order_type=CollectionOrder.TITLE_ASC,
        collection_filtering=CollectionFiltering.ADMIN,
    )
    outcome = await both.service.rules.sync(saved.id)

    assert outcome.changes == [
        CopyChange(TEST_SERVER_ID, ("1:movies",), added=2, removed=1, held=3),
        CopyChange(2, ("2:movies",), added=1, removed=1, held=2),
    ]
    assert "sort=titleSort" in manager.provider.smart_filters["1"]
    assert both.provider.member_orders == {"1": CollectionOrder.TITLE_ASC}
    # Plex filters any but a smart collection for its owner without being told.
    assert manager.provider.sent["1"].filtering is CollectionFiltering.ADMIN
    assert both.provider.sent["1"].filtering is None
    # Titles no library sync has found yet count too.
    assert (await both.service.reader.get(saved.id)).child_count == 5


async def test_a_server_added_later_is_sent_the_members_chosen_by_hand(
    manager: Manager, keyed_config: Settings
) -> None:
    both = await with_jellyfin(manager, keyed_config)
    await hold_on_jellyfin(manager, 1)
    saved = await save(both, library_rule(titles(11), sync_mode=SyncMode.APPEND))
    await both.service.editor.set_members(
        saved.id,
        CollectionMembersUpdate(
            member_ids=manager.ids[:2], order_type=CollectionOrder.TITLE_ASC
        ),
    )
    await both.service.rules.sync(saved.id)

    await edit(
        both,
        saved.id,
        rule=spanning_rule(
            {"1:movies": titles(11), "2:movies": titles(11)}, sync_mode=SyncMode.APPEND
        ),
    )
    await both.service.rules.sync(saved.id)

    assert manager.provider.members == {"1": ["m0", "m1"]}
    assert both.provider.members == {"1": ["j0", "j1"]}


async def test_a_copy_with_nothing_to_hold_waits_and_the_next_is_sent_its_choices(
    manager: Manager,
) -> None:
    nothing = where(FilterField.TITLE, FilterOperator.IS, "No title has this name")
    anime = where(FilterField.GENRE, FilterOperator.IS, "Animation")
    rule = spanning_rule({"1:movies": nothing, "1:shows": anime})
    saved = await save(manager, rule, title="Shows")

    outcome = await manager.service.rules.sync(saved.id)

    assert outcome.changes == [
        CopyChange(TEST_SERVER_ID, ("1:movies",), absent=True),
        CopyChange(TEST_SERVER_ID, ("1:shows",), created=True, held=1),
    ]
    assert [sent.title for sent in manager.provider.sent.values()] == ["Shows"]


async def test_members_stay_counted_where_a_server_refuses_to_make_them_again(
    manager: Manager,
) -> None:
    detail = await created(manager, MOVIE_AND_SHOW, title="Everything")
    manager.provider.refused_libraries = {"1:shows"}
    manager.provider.gone = {"2"}

    outcome = await manager.service.rules.sync(detail.id)

    assert outcome.errors == "Create failed"
    kept = await manager.service.reader.get(detail.id)
    assert manager.ids[0] in kept.member_ids


@pytest.mark.parametrize("smart", [False, True], ids=["regular", "smart"])
async def test_a_collection_a_failed_creation_left_is_found_not_made_again(
    manager: Manager, *, smart: bool
) -> None:
    """A server can make a collection and still fail the request that asked."""
    manager.provider.titled["saga"] = PlacedCollection(
        "77", "/collections/Saga", smart=smart
    )
    manager.provider.members["77"] = ["m9"]

    detail = await save(manager, chosen(manager, [manager.ids[0]]))
    outcome = await manager.service.rules.sync(detail.id)

    [change] = outcome.changes
    assert change.created is smart
    row = await stored(manager, detail.id)
    if smart:
        # A smart collection is not what a regular one needs: Overture makes its own.
        assert manager.provider.created == ["Saga"]
        assert [copy.server_item_id for copy in row.copies] == ["1"]
    else:
        assert manager.provider.created == []
        [copy] = row.copies
        assert (copy.server_item_id, copy.server_path) == ("77", "/collections/Saga")
        # Append keeps what the server has beside what the rule selects.
        assert manager.provider.members["77"] == ["m0", "m9"]


async def test_a_server_collection_reusing_a_deleted_ones_id_has_one_owner(
    manager: Manager, database: Database
) -> None:
    """Jellyfin gives a BoxSet made again the ID of the one it deleted."""
    stale = await create_unmanaged(manager)
    manager.provider.created = []

    detail = await created(manager, chosen(manager, [manager.ids[0]]), title="Again")

    async with database.read_session() as session:
        repository = CollectionRepository(session)
        assert await repository.get(stale) is None
        owner = await repository.find_server(TEST_SERVER_ID, "1")
    assert owner is not None
    assert owner.id == detail.id


async def test_a_collection_loses_only_the_copy_another_took_the_id_of(
    manager: Manager,
) -> None:
    detail = await created(manager, MOVIE_AND_SHOW, title="Everything")
    manager.provider.created = []

    await created(manager, chosen(manager, [manager.ids[0]]), title="Again")

    assert await server_copies(manager, detail.id) == {"1:movies": None, "1:shows": "2"}


async def test_a_server_collection_adopted_while_a_sync_waits_for_it_stays(
    manager: Manager, database: Database
) -> None:
    unmanaged = await create_unmanaged(manager)
    async with rewriting(manager, unmanaged) as row:
        # The server's own collection of the franchise, under its own name.
        row.title = "Saga Collection"
        row.tmdb_collection_id = 10
    async with manager.asset_locks.acquire(f"collection:{unmanaged}"):
        creating = asyncio.create_task(
            created(manager, chosen(manager, [manager.ids[0]]), tmdb_collection_id=10)
        )
        # While the new collection's sync waits to take its copy over, the
        # server's collection is adopted.
        await asyncio.sleep(0.2)
        async with database.write_session() as session:
            session.add(managing_rule(unmanaged))
    detail = await creating

    kept = await stored(manager, unmanaged)
    assert kept.rule is not None
    assert [copy.server_item_id for copy in kept.placed] == ["1"]
    assert [copy.server_item_id for copy in detail.copies] == ["2"]


async def test_one_boxset_holds_every_library_on_jellyfin(
    manager: Manager, keyed_config: Settings
) -> None:
    provider = JellyfinProvider(keyed_config)
    jellyfin = beside(manager, keyed_config, provider)
    saved = await save(jellyfin, MOVIE_AND_SHOW, title="Everything")
    assert len((await stored(manager, saved.id)).copies) == 1
    detail = await synced(jellyfin, saved.id)

    assert provider.created == ["Everything"]
    assert provider.members == {"1": ["m0", "s1"]}
    row = await stored(manager, detail.id)
    assert [(copy.server_item_id, copy.library_ids) for copy in row.copies] == [
        ("1", ("1:movies", "1:shows"))
    ]

    await jellyfin.service.editor.delete(detail.id)
    assert provider.deleted == ["1"]


async def test_a_boxset_the_server_holds_is_the_one_kept_of_those_saved_apart(
    manager: Manager, keyed_config: Settings
) -> None:
    provider = JellyfinProvider(keyed_config)
    jellyfin = beside(manager, keyed_config, provider)
    saved = await save(jellyfin, library_rule(titles(11)), title="Everything")
    shows = MOVIE_AND_SHOW.libraries[1].criteria
    async with rewriting(manager, saved.id) as row:
        row.copies.append(
            server_copy("1:shows", "2", media_type=MediaType.SHOW, criteria=shows)
        )
    provider.members["2"] = ["s1"]

    await jellyfin.service.rules.sync(saved.id)

    assert (provider.created, provider.deleted) == ([], [])
    assert provider.members == {"2": ["m0", "s1"]}


async def test_libraries_saved_apart_fold_into_one_boxset(
    manager: Manager, keyed_config: Settings
) -> None:
    """An upgrade keeps the BoxSets of a set's per-library collections apart."""
    provider = JellyfinProvider(keyed_config)
    jellyfin = beside(manager, keyed_config, provider)
    detail = await created(jellyfin, MOVIE_AND_SHOW, title="Everything")
    provider.members["2"] = ["s1"]
    async with rewriting(manager, detail.id) as row:
        row.remove_library(row.libraries[1])
    async with rewriting(manager, detail.id) as row:
        row.copies.append(
            server_copy(
                "1:shows",
                "2",
                media_type=MediaType.SHOW,
                criteria=MOVIE_AND_SHOW.libraries[1].criteria,
            )
        )

    outcome = await jellyfin.service.rules.sync(detail.id)

    assert [change.deleted for change in outcome.changes if change.deleted] == [
        "merged into the server's one collection for them"
    ]
    assert provider.deleted == ["2"]
    assert provider.members["1"] == ["m0", "s1"]
    assert await server_copies(manager, detail.id) == {"1:movies": "1", "1:shows": "1"}


async def test_adding_a_library_reaches_the_server_only_when_synced(
    manager: Manager,
) -> None:
    identity = await create(manager, [manager.ids[0]])
    await edit(manager, identity, rule=MOVIE_AND_SHOW)
    assert manager.provider.created == ["Saga"]

    await manager.service.rules.sync(identity)

    assert manager.provider.created == ["Saga", "Saga"]
    assert manager.provider.members["2"] == ["s1"]
    detail = await manager.service.reader.get(identity)
    assert detail.media_types == [MediaType.MOVIE, MediaType.SHOW]
    assert detail.rule is not None
    assert [entry.library_id for entry in detail.rule.libraries] == [
        "1:movies",
        "1:shows",
    ]


async def test_removing_a_library_takes_its_copy_off_at_the_next_sync(
    manager: Manager,
) -> None:
    detail = await created(manager, MOVIE_AND_SHOW, title="Everything")
    await edit(manager, detail.id, rule=library_rule(titles(11)))

    # Saving never touches the server; the library waits for the next sync.
    assert manager.provider.deleted == []
    saved = await manager.service.reader.get(detail.id)
    assert saved.rule is not None
    assert [entry.library_id for entry in saved.rule.libraries] == ["1:movies"]

    await manager.service.rules.sync(detail.id)

    assert manager.provider.deleted == ["2"]
    synced = await manager.service.reader.get(detail.id)
    assert synced.library_ids == ["1:movies"]
    assert [member.title for member in await members(manager, synced)] == ["First"]


async def test_a_library_taken_out_stays_until_its_server_deletes_the_copy(
    manager: Manager, monkeypatch: pytest.MonkeyPatch
) -> None:
    detail = await created(manager, MOVIE_AND_SHOW, title="Everything")
    await edit(manager, detail.id, rule=library_rule(titles(11)))

    with monkeypatch.context() as refusing:
        refusing.setattr(
            manager.provider.collections,
            "delete",
            AsyncMock(side_effect=MediaServerError("Read only")),
        )
        outcome = await manager.service.rules.sync(detail.id)

    assert outcome.errors == "Read only"
    assert await server_copies(manager, detail.id) == {"1:movies": "1", "1:shows": "2"}

    await manager.service.rules.sync(detail.id)

    assert manager.provider.deleted == ["2"]
    assert await server_copies(manager, detail.id) == {"1:movies": "1"}


async def test_what_a_server_that_left_holds_keeps_no_other_copy_from_going(
    manager: Manager,
) -> None:
    detail = await created(
        manager, library_rule(titles(11), delete_when_inactive=True), title="Holiday"
    )
    await span_second_server(manager, detail.id)
    async with rewriting(manager, detail.id) as row:
        away, here = row.copies[1], row.copies[0]
        row.copies.remove(here)
    async with rewriting(manager, detail.id) as row:
        # The copy on the server here comes after the one that left.
        row.copies.append(
            server_copy("1:movies", "1", criteria=criteria_of(away.libraries[0]))
        )
    manager.provider.gone = {"1"}

    # The one deleted on its server is found gone, and made again.
    await manager.service.rules.sync(detail.id)
    assert manager.provider.created == ["Holiday", "Holiday"]

    async with rewriting(manager, detail.id) as row:
        assert row.rule is not None
        row.rule.active_start_mmdd, row.rule.active_end_mmdd = "01-01", "01-02"
    await manager.service.rules.sync(detail.id)
    assert manager.provider.deleted == ["2"]
    assert await server_copies(manager, detail.id) == {
        "2:movies": "away",
        "1:movies": None,
    }


async def test_removing_a_library_keeps_the_boxset_the_others_hold_on_jellyfin(
    manager: Manager, keyed_config: Settings
) -> None:
    provider = JellyfinProvider(keyed_config)
    jellyfin = beside(manager, keyed_config, provider)
    detail = await created(jellyfin, MOVIE_AND_SHOW, title="Everything")
    await edit(jellyfin, detail.id, rule=library_rule(titles(11)))

    await jellyfin.service.rules.sync(detail.id)

    assert provider.deleted == []
    synced = await jellyfin.service.reader.get(detail.id)
    assert [copy.server_item_id for copy in synced.copies] == ["1"]
    assert provider.members == {"1": ["m0"]}


async def test_a_library_with_nothing_to_hold_gets_no_copy_until_it_has(
    manager: Manager,
) -> None:
    rule = spanning_rule(
        {
            "1:movies": titles(11),
            "1:shows": where(FilterField.TITLE, FilterOperator.IS, "Not yet"),
        }
    )
    detail = await created(manager, rule, title="Everything")
    assert manager.provider.created == ["Everything"]
    row = await stored(manager, detail.id)
    assert [copy.server_item_id for copy in row.copies] == ["1", None]


async def test_a_server_leaving_keeps_managed_collections_and_forgets_its_own(
    manager: Manager, keyed_config: Settings, database: Database
) -> None:
    await MediaServerRoster(
        database=database, provider_registry=ProviderRegistry(app_config=keyed_config)
    ).reconcile()
    saga = await created(
        manager,
        chosen(
            manager,
            collection_mode=CollectionMode.HIDE_ITEMS,
            visible_home=True,
            order_type=CollectionOrder.CUSTOM,
        ),
    )
    unmanaged = await created(manager, title="Theirs")
    async with database.write_session() as session:
        rule = await CollectionRepository(session).rule(unmanaged.id)
        await session.delete(rule)

    configure(keyed_config, type=ServerType.JELLYFIN)
    configure(keyed_config, url="http://jellyfin.test:8096")
    await MediaServerRoster(
        database=database, provider_registry=ProviderRegistry(app_config=keyed_config)
    ).reconcile()

    async with database.read_session() as session:
        repo = CollectionRepository(session)
        assert await repo.get(unmanaged.id) is None
        row = await repo.get(saga.id)
        libraries = await LibraryRepository(session).listed()
    assert row is not None
    # Its Plex copy waits for Plex's return, or for a sync to move the
    # collection to the library its titles turn up in; its choices stay, and
    # each server keeps those it can.
    assert [(copy.server_id, copy.server_item_id) for copy in row.copies] == [(1, "1")]
    assert row.rule is not None
    assert (row.rule.collection_mode, row.rule.visible_home, row.rule.order_type) == (
        CollectionMode.HIDE_ITEMS,
        True,
        CollectionOrder.CUSTOM,
    )
    assert all(library.server_id != 1 for library in libraries)


async def test_a_collection_takes_over_the_server_one_of_its_title(
    manager: Manager, database: Database
) -> None:
    saved = await save(manager)
    manager.provider.members["9"] = []
    async with database.write_session() as session:
        session.add(
            stored_collection(
                server_item_id="9",
                library_id="1:movies",
                title="Saga",
            )
        )

    detail = await synced(manager, saved.id)

    assert manager.provider.created == []
    assert [copy.server_item_id for copy in detail.copies] == ["9"]
    assert [row.title for row in await manager.service.reader.listed()] == ["Saga"]


async def test_a_collection_takes_over_the_server_one_of_its_franchise(
    manager: Manager, database: Database
) -> None:
    saved = await save(manager)
    manager.provider.members["9"] = []
    async with database.write_session() as session:
        row = await session.get(MediaCollection, saved.id)
        assert row is not None
        row.tmdb_collection_id = 1565
        session.add(row)
        # Emby names the franchise collection it makes after TMDB.
        session.add(
            stored_collection(
                server_item_id="9",
                library_id="1:movies",
                title="Saga Collection",
                tmdb_collection_id=1565,
                server_path="/collections/Saga Collection",
            )
        )

    detail = await synced(manager, saved.id)

    assert manager.provider.created == []
    assert [copy.server_item_id for copy in detail.copies] == ["9"]
    [copy] = (await stored(manager, saved.id)).copies
    assert copy.server_path == "/collections/Saga Collection"
    assert [row.title for row in await manager.service.reader.listed()] == ["Saga"]


@pytest.mark.parametrize("franchise", [None, 1565])
async def test_a_collection_leaves_the_servers_others_alone(
    manager: Manager, franchise: int | None
) -> None:
    manager.provider.members |= {"7": ["m0"], "8": ["m1"]}
    async with manager.database.write_session() as session:
        session.add_all(
            stored_collection(
                server_item_id=server_item_id,
                library_id="1:movies",
                title=f"Another {server_item_id}",
                tmdb_collection_id=other,
            )
            for server_item_id, other in (("7", None), ("8", 645))
        )

    detail = await created(manager, tmdb_collection_id=franchise)

    assert manager.provider.created == ["Saga"]
    assert [copy.server_item_id for copy in detail.copies] == ["1"]
    assert (manager.provider.members["7"], manager.provider.members["8"]) == (
        ["m0"],
        ["m1"],
    )
    assert manager.provider.deleted == []


async def test_a_collection_takes_over_one_server_collection_per_library(
    manager: Manager, database: Database
) -> None:
    saved = await save(manager)
    manager.provider.members |= {"8": [], "9": []}
    async with database.write_session() as session:
        for server_item_id in ("8", "9"):
            session.add(
                stored_collection(
                    server_item_id=server_item_id,
                    library_id="1:movies",
                    title="Saga",
                )
            )

    detail = await synced(manager, saved.id)

    # The other is still on the server, so it stays listed.
    listed = [
        copy.server_item_id
        for row in await manager.service.reader.listed()
        for copy in row.copies
    ]
    assert len(detail.copies) == 1
    assert sorted(map(str, listed)) == ["8", "9"]


@pytest.mark.parametrize("refused", [False, True])
async def test_one_boxset_takes_over_those_a_server_kept_per_library(
    manager: Manager,
    keyed_config: Settings,
    monkeypatch: pytest.MonkeyPatch,
    *,
    refused: bool,
) -> None:
    """Jellyfin keeps one for all of them, so one goes unless Jellyfin refuses."""
    provider = JellyfinProvider(keyed_config)
    jellyfin = beside(manager, keyed_config, provider)
    saved = await save(jellyfin, MOVIE_AND_SHOW, title="Everything")
    provider.members |= {"8": [], "9": []}
    async with manager.database.write_session() as session:
        for server_item_id, library_id, media_type in (
            ("8", "1:movies", MediaType.MOVIE),
            ("9", "1:shows", MediaType.SHOW),
        ):
            session.add(
                stored_collection(
                    server_item_id=server_item_id,
                    library_id=library_id,
                    media_type=media_type,
                    title="Everything",
                )
            )
    if refused:
        monkeypatch.setattr(
            provider.collections,
            "delete",
            AsyncMock(side_effect=MediaServerError("Read only")),
        )

    outcome = await jellyfin.service.rules.sync(saved.id)

    assert (outcome.errors is not None) is refused
    assert provider.members["8"] == ["m0", "s1"]
    assert provider.deleted == ([] if refused else ["9"])
    # The one still on the server stays listed.
    assert sorted(
        copy.server_item_id or ""
        for row in await jellyfin.service.reader.listed()
        for copy in row.copies
    ) == (["8", "9"] if refused else ["8"])


async def test_collections_sets_and_schedules_follow_a_moved_library(
    manager: Manager, keyed_config: Settings, database: Database
) -> None:
    saga = await created(manager)
    await save_group(manager, "Decades", generator=movie_set(SetDimension.DECADE))
    async with database.write_session() as session:
        session.add(
            SavedSchedule(
                kind=ScheduleKind.ASSETS,
                name="Nightly",
                cron_expression="0 3 * * *",
                payload={"library_ids": ["1:movies", "1:shows"]},
                created_at=utc_now(),
                updated_at=utc_now(),
            )
        )
        # The server now lists the movies under another library.
        await LibraryRepository(session).record(
            TEST_SERVER_ID,
            [
                ServerSection(
                    "new-movies", "Films", MediaType.MOVIE, library_id="1:new-movies"
                ),
                ServerSection("shows", "Shows", MediaType.SHOW, library_id="1:shows"),
            ],
            utc_now(),
        )
    reconciler = make_reconciler(keyed_config, database, publisher=manager.publisher)

    followed = await reconciler.follow_moved_libraries(
        Counter(
            {
                ("1:movies", MediaType.MOVIE, "1:new-movies"): 3,
                ("1:movies", MediaType.MOVIE, "1:shows"): 1,
            }
        )
    )

    assert followed == [("1:movies", "1:new-movies")]
    assert (await manager.service.reader.get(saga.id)).library_ids == ["1:new-movies"]
    policy = await manager.service.groups.policy("Decades")
    assert policy.generator is not None
    assert policy.generator.library_ids == ["1:new-movies"]
    async with database.read_session() as session:
        (schedule,) = (await session.exec(select(SavedSchedule))).all()
    assert schedule.payload["library_ids"] == ["1:new-movies", "1:shows"]


async def test_a_library_taken_out_before_its_first_sync_leaves_the_collection(
    manager: Manager,
) -> None:
    both = [
        CollectionLibraryCriteria(library_id=library, criteria=titles(11))
        for library in ("1:movies", "1:extra")
    ]
    detail = await save(
        manager, CollectionRuleWrite.model_validate({"libraries": both}), title="Two"
    )
    await edit(
        manager,
        detail.id,
        rule=CollectionRuleWrite.model_validate({"libraries": both[:1]}),
    )
    row = await stored(manager, detail.id)
    assert row.library_ids == ["1:movies"]
    row.libraries[0].criteria = None
    with pytest.raises(RuntimeError, match="has no criteria"):
        criteria_of(row.libraries[0])


async def test_a_library_moved_to_another_server_waits_for_its_copy_there(
    manager: Manager, database: Database
) -> None:
    """A collection already holding the new library keeps that part alone."""
    moved = await create(manager)
    both = await save(manager, title="Both")
    await record_second_server(manager)
    async with database.write_session() as session:
        row = await session.get_one(MediaCollection, both.id)
        row.copies.append(server_copy("2:movies"))
        session.add(row)
        await session.flush()
        session.expire_all()
        await CollectionRepository(session).move_library(
            "1:movies", MediaType.MOVIE, "2:movies"
        )

    for identity in (moved, both.id):
        assert await server_copies(manager, identity) == {"2:movies": None}


async def test_an_append_counts_no_copy_on_a_server_no_longer_configured(
    manager: Manager,
) -> None:
    identity = (
        await created(
            manager,
            library_rule(titles(11), sync_mode=SyncMode.APPEND, minimum_items=1),
        )
    ).id
    manager.provider.members["1"] = ["m0", "m1"]
    await choose(manager, identity, minimum_items=3)
    await span_second_server(manager, identity)

    outcome = await manager.service.rules.sync(identity)

    assert outcome.held_back is not None
    assert outcome.held_back.startswith("2 of the 3 titles")


async def test_a_title_two_servers_hold_counts_once(
    manager: Manager, keyed_config: Settings
) -> None:
    both = await with_jellyfin(manager, keyed_config)
    first = titles(11)

    detail = await created(both, spanning_rule({"1:movies": first, "2:movies": first}))

    assert manager.provider.members == {"1": ["m0"]}
    assert both.provider.members == {"1": ["j0"]}
    assert detail.child_count == 1


async def test_only_the_copy_gone_from_the_server_is_made_again(
    manager: Manager, database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One whose server cannot say stays, as does the one taken over."""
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
    detail = await created(
        manager,
        spanning_rule(
            dict.fromkeys(
                ("1:movies", "1:extra"),
                where(FilterField.TITLE, FilterOperator.STARTS_WITH, "S"),
            ),
            minimum_items=1,
        ),
        title="Esses",
    )
    assert manager.provider.created == ["Esses", "Esses"]
    manager.provider.gone = {"2"}
    async with database.write_session() as session:
        session.add(
            stored_collection(
                server_item_id="9",
                library_id="1:extra",
                title="Esses",
            )
        )
    manager.provider.members["9"] = []

    again = await synced(manager, detail.id)

    assert sorted(str(copy.server_item_id) for copy in again.copies) == ["1", "9"]
    assert manager.provider.created == ["Esses", "Esses"]

    async def unanswered(_identity: str) -> bool:
        raise MediaServerError("No answer")

    assert manager.provider.collections is not None
    monkeypatch.setattr(manager.provider.collections, "exists", unanswered)
    kept = await synced(manager, detail.id)
    assert sorted(str(copy.server_item_id) for copy in kept.copies) == ["1", "9"]


async def test_a_collection_of_another_is_not_taken_for_its_own(
    manager: Manager,
) -> None:
    """A copy is made beside one of the same title that Overture holds elsewhere."""
    held = await create(manager)
    [copy] = (await manager.service.reader.get(held)).copies
    manager.provider.titled["twin"] = PlacedCollection(copy.server_item_id or "")

    twin = await created(manager, title="Twin")

    assert manager.provider.created == ["Saga", "Twin"]
    assert [copy.server_item_id for copy in twin.copies] == ["2"]


async def test_a_library_left_without_a_title_loses_its_copy(
    manager: Manager, database: Database
) -> None:
    async with database.write_session() as session:
        session.add(
            served_item(
                id=40,
                media_type=MediaType.MOVIE,
                title="Spare",
                tmdb_id=40,
                server_item_id="x0",
                library_id="1:extra",
            )
        )
    starts = where(FilterField.TITLE, FilterOperator.STARTS_WITH, "S")
    detail = await created(
        manager,
        spanning_rule(dict.fromkeys(("1:movies", "1:extra"), starts), minimum_items=1),
        title="Esses",
    )
    assert len(detail.copies) == 2
    async with database.write_session() as session:
        spare = await session.get_one(MediaItem, 40)
        spare.title = "Other"
        session.add(spare)

    report = RecordedReport()
    await manager.service.groups.sync_collections([detail.id], report)

    assert any("no title there meets its rule any more" in row for row in report.lines)
    assert await server_copies(manager, detail.id) == {
        "1:movies": "1",
        "1:extra": None,
    }


async def test_a_collection_works_on_while_one_of_its_servers_is_away(
    manager: Manager,
) -> None:
    detail = await created(manager, library_rule(POPULAR))
    await span_second_server(manager, detail.id)

    await manager.service.editor.set_members(
        detail.id,
        CollectionMembersUpdate(
            member_ids=manager.ids[:1], order_type=CollectionOrder.CUSTOM
        ),
    )
    ordered = await run_bulk(
        manager, "set_order", [detail.id], order_type=CollectionOrder.TITLE_ASC
    )
    assert not ordered.errors
    await save_group(manager, "Films", order_type=CollectionOrder.RELEASE_ASC)
    missing = await manager.service.arr.missing(detail.id)
    assert [title.tmdb_id for title in missing.titles] == [99]
    with pytest.raises(InvalidRequestError, match="quality profile"):
        await manager.service.arr.request_missing(detail.id, CollectionRequest())


async def test_a_smart_collection_syncs_and_goes_while_a_server_is_away(
    manager: Manager,
) -> None:
    detail = await created(
        manager,
        library_rule(where(FilterField.GENRE, FilterOperator.IS, "Action"), smart=True),
    )
    await span_second_server(manager, detail.id)

    assert (await manager.service.rules.sync(detail.id)).errors is None

    await manager.service.editor.delete(detail.id)
    assert manager.provider.deleted == ["1"]
    assert await manager.service.reader.listed() == []


async def test_a_copy_away_while_its_collection_changes_kind_waits_for_its_server(
    manager: Manager,
) -> None:
    identity = await create(manager)
    await span_second_server(manager, identity)
    await edit(
        manager,
        identity,
        rule=library_rule(
            where(FilterField.GENRE, FilterOperator.IS, "Action"), smart=True
        ),
    )
    async with rewriting(manager, identity) as row:
        # The library it is still in on the server that left.
        row.libraries[1].criteria = row.libraries[0].criteria

    await manager.service.rules.sync(identity)

    assert await server_copies(manager, identity) == {
        "1:movies": "2",
        "2:movies": "away",
    }


async def test_a_smart_collection_that_takes_over_a_jellyfin_one_stays_smart(
    manager: Manager, keyed_config: Settings
) -> None:
    both = await with_jellyfin(manager, keyed_config)
    action = where(FilterField.GENRE, FilterOperator.IS, "Action")
    detail = await created(both, library_rule(action, smart=True))
    await edit(
        both,
        detail.id,
        rule=spanning_rule({"1:movies": action, "2:movies": action}, smart=True),
    )
    async with both.database.write_session() as session:
        session.add(
            stored_collection(
                server_item_id="box",
                library_id="2:movies",
                title="Saga",
            )
        )

    outcome = await both.service.rules.sync(detail.id)

    assert outcome.errors is None
    assert (await stored(both, detail.id)).kind is CollectionKind.SMART
    assert await server_copies(both, detail.id) == {"1:movies": "1", "2:movies": "box"}
    assert manager.provider.deleted == both.provider.deleted == []


async def test_a_collection_of_the_other_kind_taken_over_on_plex_is_replaced(
    manager: Manager, database: Database
) -> None:
    detail = await created(
        manager,
        library_rule(
            where(FilterField.GENRE, FilterOperator.IS, "Action"),
            smart=True,
            delete_when_inactive=True,
            active_start_mmdd="01-01",
            active_end_mmdd="01-02",
        ),
    )
    assert detail.withheld
    manager.provider.members["made"] = ["m0"]
    async with database.write_session() as session:
        session.add(
            MediaCollection(
                title="Saga",
                kind=CollectionKind.REGULAR,
                copies=[server_copy("1:movies", "made", criteria=None)],
            )
        )
    await choose(manager, detail.id, active_end_mmdd="12-31")

    await manager.service.rules.sync(detail.id)

    assert manager.provider.deleted == ["made"]
    assert list(manager.provider.smart_filters) == ["1"]
    [listed] = await manager.service.reader.listed()
    assert (listed.id, listed.kind) == (detail.id, CollectionKind.SMART)
