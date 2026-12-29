"""Which servers have what Overture says of a collection, and why another has not."""

lazy from typing import Any
lazy from unittest.mock import AsyncMock

lazy import pytest

lazy from overture.config import Settings
lazy from overture.db.models.library import Library
lazy from overture.db.models.media_collection import MediaCollection
lazy from overture.db.models.media_item_copy import MediaItemCopy
lazy from overture.db.session import Database
lazy from overture.domain import (
    AutoArtSource,
    CollectionFiltering,
    CollectionMode,
    CollectionOrder,
    CopyState,
    FilterField,
    FilterOperator,
    MediaType,
    SyncMode,
)
lazy from overture.media_servers.errors import MediaServerError
lazy from overture.schemas.collections import CollectionMembersUpdate
lazy from overture.utils.errors import UpstreamError
lazy from tests.helpers.collection_fakes import Manager, where
lazy from tests.helpers.collection_helpers import (
    library_rule,
    spanning_rule,
    stored_collection,
    titles,
)
lazy from tests.helpers.collection_workflows import (
    choose,
    create_unmanaged,
    created,
    edit,
    rewriting,
    save,
    save_group,
    save_settings,
    synced,
    with_jellyfin,
)

SYNCED = (CopyState.SYNCED, None)

#: The same film on the fixture's Plex server and the Jellyfin one beside it.
ON_BOTH = {"1:movies": titles(11), "2:movies": titles(11)}


async def _standings(
    manager: Manager, collection_id: int
) -> dict[int, tuple[CopyState, str | None]]:
    """How each server's copy stands, by the server's number."""
    detail = await manager.service.reader.get(collection_id)
    return {copy.server_id: (copy.state, copy.reason) for copy in detail.copies}


async def test_only_the_server_that_refused_is_behind_and_says_why(
    manager: Manager, keyed_config: Settings
) -> None:
    both = await with_jellyfin(manager, keyed_config)
    detail = await save(both, spanning_rule(ON_BOTH))
    missing = (CopyState.BEHIND, "Not on the server until its next sync")
    assert await _standings(both, detail.id) == {1: missing, 2: missing}

    both.provider.fail = True
    await both.service.rules.sync(detail.id)

    refused = (CopyState.BEHIND, "Its last sync failed: Create failed")
    assert await _standings(both, detail.id) == {1: SYNCED, 2: refused}

    # What is saved while a server is away is no news to it: the reason stays.
    await edit(both, detail.id, title="Renamed")
    renamed = (CopyState.BEHIND, "Changed since its last sync: title")
    assert await _standings(both, detail.id) == {1: renamed, 2: refused}

    both.provider.fail = False
    await both.service.rules.sync(detail.id)
    assert await _standings(both, detail.id) == {1: SYNCED, 2: SYNCED}


async def test_a_changed_default_leaves_behind_the_servers_that_keep_it(
    manager: Manager, keyed_config: Settings
) -> None:
    both = await with_jellyfin(manager, keyed_config)
    detail = await created(both, spanning_rule(ON_BOTH))

    # Only Plex has collection modes.
    await save_settings(both, collection_mode_default=CollectionMode.HIDE)
    changed = (CopyState.BEHIND, "Changed since its last sync: collection mode")
    assert await _standings(both, detail.id) == {1: changed, 2: SYNCED}

    await save_settings(both)
    assert await _standings(both, detail.id) == {1: SYNCED, 2: SYNCED}


@pytest.mark.parametrize(
    ("choice", "named", "servers"),
    [
        ({"summary_format": "All of it"}, "summary", {1, 2}),
        ({"sort_title_format": "1 {title}"}, "sort title", {1, 2}),
        ({"order_type": CollectionOrder.TITLE_ASC}, "order", {1, 2}),
        ({"limit": 5}, "criteria", {1, 2}),
        ({"sync_mode": SyncMode.APPEND}, "sync mode", {1, 2}),
        ({"delete_below_minimum": True}, "minimum", {1, 2}),
        (
            {"collection_filtering": CollectionFiltering.ADMIN},
            "collection filtering",
            {1},
        ),
        ({"visible_shared": True}, "visibility", {1}),
        ({"home_order": 3}, "Home order", {1}),
        ({"member_label": "Saga"}, "member label", {1}),
    ],
)
async def test_a_changed_choice_is_named_on_the_servers_that_take_it(
    manager: Manager,
    keyed_config: Settings,
    choice: dict[str, Any],
    named: str,
    servers: set[int],
) -> None:
    both = await with_jellyfin(manager, keyed_config)
    detail = await created(both, spanning_rule(ON_BOTH, member_label="Films"))

    await choose(both, detail.id, **choice)

    changed = (CopyState.BEHIND, f"Changed since its last sync: {named}")
    assert await _standings(both, detail.id) == {
        server_id: changed if server_id in servers else SYNCED for server_id in (1, 2)
    }
    await both.service.rules.sync(detail.id)
    assert await _standings(both, detail.id) == {1: SYNCED, 2: SYNCED}


async def test_a_collection_its_set_drops_is_behind_until_it_leaves(
    manager: Manager,
) -> None:
    detail = await created(manager)
    async with rewriting(manager, detail.id) as row:
        row.deselected = True

    assert (await _standings(manager, detail.id))[1] == (
        CopyState.BEHIND,
        "Changed since its last sync: collection set",
    )


async def test_a_change_undone_before_a_sync_leaves_nothing_behind(
    manager: Manager,
) -> None:
    detail = await created(manager, library_rule(titles(11)))
    await edit(manager, detail.id, rule=library_rule(titles(12)))
    assert (await _standings(manager, detail.id))[1] == (
        CopyState.BEHIND,
        "Changed since its last sync: criteria",
    )
    await edit(manager, detail.id, rule=library_rule(titles(11)))
    assert (await _standings(manager, detail.id))[1] == SYNCED


async def test_a_collection_kept_off_a_server_lacks_only_what_would_put_it_there(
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
    )
    # A single day long past leaves it out of season.
    await choose(manager, detail.id, active_end_mmdd="01-01")
    withheld = await synced(manager, detail.id)
    assert (withheld.withheld, await _standings(manager, detail.id)) == (
        True,
        {1: SYNCED},
    )

    await edit(manager, detail.id, title="Renamed")
    assert (await _standings(manager, detail.id))[1] == SYNCED
    await choose(manager, detail.id, active_end_mmdd="12-31")
    assert (await _standings(manager, detail.id))[1] == (
        CopyState.BEHIND,
        "Changed since its last sync: season",
    )
    assert not (await synced(manager, detail.id)).withheld
    assert (await _standings(manager, detail.id))[1] == SYNCED


async def test_a_copy_left_as_it_is_out_of_season_still_lacks_the_changes(
    manager: Manager,
) -> None:
    detail = await created(manager, library_rule(titles(11)))
    await choose(
        manager,
        detail.id,
        title="Renamed",
        active_start_mmdd="01-01",
        active_end_mmdd="01-01",
    )

    await manager.service.rules.sync(detail.id)

    assert (await _standings(manager, detail.id))[1] == (
        CopyState.BEHIND,
        "Changed since its last sync: title, season",
    )


async def test_a_template_a_new_default_breaks_says_the_next_sync_will_fail(
    manager: Manager,
) -> None:
    detail = await created(
        manager, library_rule(titles(11)), title="T" * 150, group="Long"
    )
    await save_group(manager, "Long", sort_title_format="A" * 60 + "{title}")

    shown = await manager.service.reader.get(detail.id)

    [copy] = shown.copies
    assert copy.state is CopyState.BEHIND
    assert copy.reason is not None
    assert copy.reason.startswith("Its next sync will fail: ")
    assert shown.sort_title is None


async def test_a_step_that_failed_leaves_its_choice_unconfirmed(
    manager: Manager,
) -> None:
    manager.provider.refuses_labels = True
    detail = await created(manager, library_rule(titles(11), member_label="Films"))
    unconfirmed = (CopyState.UNCONFIRMED, "Not confirmed until its next sync")
    assert await _standings(manager, detail.id) == {1: unconfirmed}

    manager.provider.refuses_labels = False
    await manager.service.rules.sync(detail.id)
    assert await _standings(manager, detail.id) == {1: SYNCED}


async def test_a_failed_step_that_sends_no_choice_leaves_the_copy_synced(
    manager: Manager,
) -> None:
    await save_settings(manager, collection_auto_art=[AutoArtSource.TMDB])
    manager.art.fail = True

    detail = await created(manager, library_rule(titles(11)))

    assert detail.sync_failed
    assert await _standings(manager, detail.id) == {1: SYNCED}


async def test_an_upgraded_copy_is_not_confirmed_until_it_syncs(
    manager: Manager,
) -> None:
    detail = await created(manager, library_rule(titles(11)))
    async with rewriting(manager, detail.id) as row:
        [copy] = row.copies
        copy.applied = {
            name: value
            for name, value in (copy.applied or {}).items()
            if name != "minimum"
        }

    assert await _standings(manager, detail.id) == {
        1: (CopyState.UNCONFIRMED, "Not confirmed until its next sync")
    }
    await manager.service.rules.sync(detail.id)
    assert await _standings(manager, detail.id) == {1: SYNCED}


async def test_a_collection_overture_does_not_manage_is_what_its_server_has(
    manager: Manager,
) -> None:
    identity = await create_unmanaged(manager)
    assert await _standings(manager, identity) == {1: SYNCED}


async def test_members_chosen_by_hand_replace_each_servers_own_once(
    manager: Manager, keyed_config: Settings
) -> None:
    """Append keeps what a server has, but for members chosen since it was sent any."""
    both = await with_jellyfin(manager, keyed_config)
    jellyfin = both.provider
    rule = spanning_rule(ON_BOTH, sync_mode=SyncMode.APPEND)
    detail = await created(both, rule)
    manager.provider.members["1"] = ["m0", "m2"]
    jellyfin.members["1"] = ["j0", "j9"]
    await both.service.editor.set_members(
        detail.id,
        CollectionMembersUpdate(
            member_ids=[manager.ids[0], manager.ids[1]],
            order_type=CollectionOrder.CUSTOM,
        ),
    )
    waiting = (CopyState.BEHIND, "Changed since its last sync: members")
    assert await _standings(both, detail.id) == {1: waiting, 2: waiting}

    jellyfin.fail = True
    await both.service.rules.sync(detail.id)

    assert manager.provider.members["1"] == ["m0", "m1"]
    assert (await _standings(both, detail.id))[1] == SYNCED

    # Plex has taken them, so what someone adds there since stays.
    manager.provider.members["1"].append("m2")
    jellyfin.fail = False
    await both.service.rules.sync(detail.id)

    assert manager.provider.members["1"] == ["m0", "m1", "m2"]
    assert jellyfin.members["1"] == ["j0"]
    assert await _standings(both, detail.id) == {1: SYNCED, 2: SYNCED}


async def test_members_chosen_by_hand_outlive_the_copy_they_wait_for(
    manager: Manager,
) -> None:
    detail = await created(manager, library_rule(titles(11), sync_mode=SyncMode.APPEND))
    await manager.service.editor.set_members(
        detail.id,
        CollectionMembersUpdate(
            member_ids=manager.ids[:2], order_type=CollectionOrder.CUSTOM
        ),
    )
    # Someone deletes it on the server before the sync that would send them.
    manager.provider.gone.add("1")

    again = await synced(manager, detail.id)

    assert manager.provider.members["2"] == ["m0", "m1"]
    assert again.member_ids == manager.ids[:2]


async def test_a_copy_turns_smart_when_its_server_can_take_it(
    manager: Manager, keyed_config: Settings
) -> None:
    """Plex replaces a regular copy, even one that was away when the kind changed."""
    both = await with_jellyfin(manager, keyed_config)
    action = where(FilterField.GENRE, FilterOperator.IS, "Action")
    rule = {"1:movies": action, "2:movies": action}
    detail = await created(both, spanning_rule(rule))
    await edit(both, detail.id, rule=spanning_rule(rule, smart=True))
    # Jellyfin keeps a regular collection of the same titles either way.
    states = {
        key: state for key, (state, _) in (await _standings(both, detail.id)).items()
    }
    assert states == {1: CopyState.BEHIND, 2: CopyState.SYNCED}
    manager.provider.fail = True
    await both.service.rules.sync(detail.id)
    assert (await _standings(both, detail.id))[1][0] is CopyState.BEHIND

    manager.provider.fail = False
    await both.service.rules.sync(detail.id)

    assert manager.provider.deleted == ["1"]
    assert await _standings(both, detail.id) == {1: SYNCED, 2: SYNCED}


async def test_a_second_collection_of_its_title_goes_where_a_server_keeps_one(
    manager: Manager, keyed_config: Settings, database: Database
) -> None:
    """Jellyfin holds every library in one collection, so another there joins it."""
    both = await with_jellyfin(manager, keyed_config)
    jellyfin = both.provider
    jellyfin.members |= {"films": ["j0"], "more": ["j1"]}
    async with database.write_session() as session:
        session.add(
            Library(id="2:more", media_type=MediaType.MOVIE, server_id=2, title="More")
        )
        await session.flush()
        session.add(
            MediaItemCopy(
                media_item_id=manager.ids[1],
                server_id=2,
                server_item_id="j1",
                library_id="2:more",
                media_type=MediaType.MOVIE,
            )
        )
    detail = await save(
        both, spanning_rule({"2:movies": titles(11), "2:more": titles(12)})
    )
    async with database.write_session() as session:
        session.add_all(
            stored_collection(server_item_id=item, library_id=library, title="Saga")
            for item, library in (("films", "2:movies"), ("more", "2:more"))
        )

    await both.service.rules.sync(detail.id)

    assert (jellyfin.created, jellyfin.deleted) == ([], ["more"])
    async with database.read_session() as session:
        row = await session.get_one(MediaCollection, detail.id)
    assert [(copy.server_item_id, copy.library_ids) for copy in row.copies] == [
        ("films", ("2:movies", "2:more"))
    ]
    assert len(await both.service.reader.listed()) == 1


async def test_deleting_it_from_the_servers_goes_on_past_one_that_refuses(
    manager: Manager, keyed_config: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """What the others did is kept, and the next sync makes theirs again."""
    both = await with_jellyfin(manager, keyed_config)
    detail = await created(both, spanning_rule(ON_BOTH))
    missing = (CopyState.BEHIND, "Not on the server until its next sync")

    with monkeypatch.context() as patched:
        patched.setattr(
            manager.provider.collections,
            "delete",
            AsyncMock(side_effect=MediaServerError("Plex is busy")),
        )
        for target in ("server", "both"):
            with pytest.raises(UpstreamError, match="Plex is busy"):
                await both.service.editor.delete(detail.id, target=target)
            assert await _standings(both, detail.id) == {1: SYNCED, 2: missing}

    await both.service.editor.delete(detail.id, target="server")
    assert await _standings(both, detail.id) == {1: missing, 2: missing}
