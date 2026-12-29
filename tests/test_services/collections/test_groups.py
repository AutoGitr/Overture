"""Groups: their names, the policy their collections inherit, and removal."""

lazy from unittest.mock import AsyncMock

lazy import pytest
lazy from pydantic import ValidationError

lazy from overture.config import Settings
lazy from overture.db.models.saved_schedule import SavedSchedule
lazy from overture.db.session import Database
lazy from overture.domain import (
    ArtStyle,
    AutoArtSource,
    CollectionMode,
    CollectionOrder,
    CollectionPosterStyle,
    CopyState,
    FilterField,
    FilterOperator,
    JobOutcome,
    MediaType,
    ScheduleKind,
    SetDimension,
    SyncMode,
)
lazy from overture.media_servers.errors import MediaServerError
lazy from overture.repositories.collections import CollectionRepository
lazy from overture.repositories.saved_schedules import SavedScheduleRepository
lazy from overture.schemas.collections import (
    CollectionAdoptionRequest,
    CollectionGenerator,
    CollectionGroupDelete,
    CollectionGroupPolicy,
    CollectionGroupRename,
    CollectionWrite,
)
lazy from overture.schemas.criteria import (
    MdblistSource,
)
lazy from overture.services.collection_policy.locks import COLLECTIONS_LOCK
lazy from overture.utils.errors import (
    ConflictError,
    InvalidRequestError,
    NotFoundError,
    UpstreamError,
)
lazy from overture.utils.time import utc_now
lazy from tests.helpers.collection_fakes import (
    Manager,
    beside,
    where,
)
lazy from tests.helpers.collection_helpers import behind, library_rule, sources, titles
lazy from tests.helpers.collection_workflows import (
    RefusedError,
    add_set,
    create,
    created,
    delete_group,
    edit,
    errors,
    group_sync,
    movie_set,
    save,
    save_group,
    save_settings,
    synced,
    with_jellyfin,
)
lazy from tests.helpers.waits import waits_for


@pytest.mark.parametrize("target", ["move", "orphan", "both"])
async def test_group_deletion_targets(
    manager: Manager, database: Database, target: str
) -> None:
    identity = await create(manager)
    await edit(manager, identity, collection_group="Weekend")
    await save_group(manager, "Weekend", minimum_items=1)
    result = await manager.service.groups.delete(
        "Weekend",
        CollectionGroupDelete.model_validate(
            {"collections": target, "group": "Evenings" if target == "move" else None}
        ),
    )
    assert not result.errors
    assert manager.provider.deleted == (["1"] if target == "both" else [])
    # The collection was made in Films, which stays, empty.
    assert await manager.service.groups.names() == (
        ["Evenings", "Films"] if target == "move" else ["Films"]
    )
    async with database.read_session() as session:
        row = await CollectionRepository(session).get(identity)
        rule = await CollectionRepository(session).rule(identity)
    if target == "both":
        assert row is None
    elif target == "orphan":
        assert row is not None
        assert row.group_name is None
        assert rule is None
    else:
        assert row is not None
        assert row.group_name == "Evenings"


async def test_a_group_holding_collections_is_deleted_only_with_a_choice_for_them(
    manager: Manager,
) -> None:
    identity = await create(manager)
    await edit(manager, identity, collection_group="Weekend")
    with pytest.raises(InvalidRequestError, match="Choose what happens"):
        await delete_group(manager, "Weekend")
    with pytest.raises(InvalidRequestError, match="another group"):
        await delete_group(manager, "Weekend", collections="move", group="weekend")
    with pytest.raises(ValidationError, match="Name the group"):
        CollectionGroupDelete(collections="move")
    # A group without collections goes without a choice, as any group can.
    await delete_group(manager, "Films")
    assert await manager.service.groups.names() == ["Weekend"]
    # No collection Overture manages is left without a group.
    with pytest.raises(InvalidRequestError, match="Choose a group"):
        await edit(manager, identity, collection_group=None)
    assert (await manager.service.reader.get(identity)).collection_group == "Weekend"


async def test_group_delete_failure_preserves_group_for_retry(
    manager: Manager, monkeypatch: pytest.MonkeyPatch
) -> None:
    identity = await create(manager)
    await edit(manager, identity, collection_group="Weekend")
    monkeypatch.setattr(
        manager.provider.collections,
        "delete",
        AsyncMock(side_effect=MediaServerError("Offline")),
    )
    result = await delete_group(manager, "Weekend", collections="both")
    assert identity in result.errors
    assert await manager.service.groups.names() == ["Films", "Weekend"]


async def test_a_separator_the_server_keeps_leaves_its_group_for_a_retry(
    manager: Manager, monkeypatch: pytest.MonkeyPatch
) -> None:
    identity = await create(manager)
    await save_group(manager, "Films", separator=True)
    await group_sync(manager, "Films")
    manager.publisher.events.clear()
    monkeypatch.setattr(
        manager.provider.collections,
        "delete",
        AsyncMock(side_effect=MediaServerError("Offline")),
    )

    result = await delete_group(manager, "Films", collections="orphan")

    assert result.collection_ids == [identity]
    assert list(result.errors.values()) == ["Offline"]
    assert await manager.service.groups.names() == ["Films"]
    assert ("collections.changed", None) in manager.publisher.events


async def test_a_set_that_cannot_run_yet_is_saved_for_the_next_sync(
    manager: Manager, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        manager.tmdb,
        "get_collection",
        AsyncMock(side_effect=UpstreamError("Could not reach TMDB")),
    )

    await add_set(manager, "Franchises", generator=movie_set(SetDimension.FRANCHISE))

    policy = await manager.service.groups.policy("Franchises")
    assert policy.generator == movie_set(SetDimension.FRANCHISE)
    assert ("collections.changed", None) in manager.publisher.events


async def test_group_rename_preserves_defaults_and_rejects_collisions(
    manager: Manager,
) -> None:
    identity = await create(manager)
    await edit(manager, identity, collection_group="Weekend")
    await save_group(manager, "Weekend", sort_title_format="01_{title}")
    await manager.service.groups.rename("Weekend", "Evenings")
    assert (await manager.service.reader.get(identity)).collection_group == "Evenings"
    assert (
        await manager.service.groups.policy("Evenings")
    ).sort_title_format == "01_{title}"
    await save_group(manager, "Other")
    with pytest.raises(ConflictError, match="already exists"):
        await manager.service.groups.rename("Evenings", "Other")
    with pytest.raises(NotFoundError, match="not found"):
        await manager.service.groups.rename("Nothing", "Shows")


async def test_group_art_orders_read_back_as_their_enums(manager: Manager) -> None:
    await save_group(
        manager,
        "Weekend",
        auto_art=[AutoArtSource.GENERATE],
        overturedb_posters=[CollectionPosterStyle.INDIVIDUAL],
    )
    # Warnings are errors, so a stored string read back as the enum's value
    # fails here when the policy is serialised.
    saved = await manager.service.groups.policy("Weekend")
    assert saved.model_dump(mode="json")["auto_art"] == ["generate"]
    assert saved.auto_art == [AutoArtSource.GENERATE]


async def test_schedules_keep_running_a_renamed_group(
    manager: Manager, database: Database
) -> None:
    await save_group(manager, "Weekend")
    async with database.write_session() as session:
        for kind, groups in (
            (ScheduleKind.SYNC, ["Weekend", "Other"]),
            (ScheduleKind.ASSETS, ["Weekend"]),
        ):
            session.add(
                SavedSchedule(
                    kind=kind,
                    name="Nightly",
                    cron_expression="0 3 * * *",
                    payload={"collection_groups": groups},
                    created_at=utc_now(),
                    updated_at=utc_now(),
                )
            )

    await manager.service.groups.rename("Weekend", "Evenings")

    async with database.read_session() as session:
        repository = SavedScheduleRepository(session)
        assert [
            record.payload["collection_groups"] for record in await repository.named()
        ] == [["Evenings", "Other"], ["Evenings"]]


async def test_inherited_placeholders_resolve_group_before_global(
    manager: Manager,
) -> None:
    await save_group(manager, "Weekend", sort_title_format="", minimum_items=4)
    defaults = await manager.service.reader.inherited_policy("Weekend")
    assert defaults.sort_title_format == ""
    assert defaults.minimum_items == 4
    # A group's automatic art inherits the global choice, which its form names.
    global_defaults = await manager.service.reader.inherited_policy()
    assert (
        global_defaults.auto_art,
        global_defaults.generated_style,
        global_defaults.backgrounds,
    ) == ([], ArtStyle.DARK, True)


async def test_custom_group_round_trips_and_joins_group_choices(
    manager: Manager,
) -> None:
    identity = await create(manager)
    detail = await edit(manager, identity, collection_group="  Weekend  ")
    assert detail.collection_group == "Weekend"
    groups = await manager.service.groups.names()
    assert groups == ["Films", "Weekend"]
    listed = await manager.service.reader.listed()
    assert listed[0].collection_group == "Weekend"
    # A blank group is no group, which a collection Overture manages must name.
    with pytest.raises(InvalidRequestError, match="Choose a group"):
        await edit(manager, identity, collection_group=" ")


async def test_group_defaults_and_explicit_rule_choices_resolve_in_order(
    manager: Manager,
) -> None:
    identity = await create(manager)
    await save_settings(
        manager,
        collection_minimum_items=3,
        collection_delete_below_minimum=True,
        collection_auto_art=[AutoArtSource.OVERTUREDB, AutoArtSource.TMDB],
    )
    policy = CollectionGroupPolicy(
        sync_mode=SyncMode.SYNC,
        minimum_items=2,
        delete_below_minimum=False,
        auto_art=[],
        collection_mode=CollectionMode.HIDE,
        sort_title_format="+{group} - {title}",
    )
    await manager.service.groups.save_policy("Weekend", policy)
    assert await manager.service.groups.policy("Weekend") == policy
    await edit(manager, identity, collection_group="Weekend")
    await synced(manager, identity)
    assert manager.provider.sent["1"].mode is CollectionMode.HIDE
    assert manager.provider.sent["1"].sort_title == "+Weekend - Saga"
    await edit(
        manager, identity, rule=library_rule(sources(MdblistSource(identifiers=["42"])))
    )
    await manager.service.rules.sync(identity)
    detail = await manager.service.reader.get(identity)
    assert len(detail.member_ids) == 2
    assert not detail.below_minimum
    assert manager.art.selections == []
    await edit(
        manager,
        identity,
        rule=library_rule(
            sources(MdblistSource(identifiers=["42"])),
            minimum_items=3,
            delete_below_minimum=False,
        ),
    )
    result = await manager.service.rules.sync(identity)
    assert result.skipped
    assert not result.withheld
    listed = await manager.service.reader.listed()
    assert listed[0].below_minimum
    await edit(
        manager,
        identity,
        rule=library_rule(
            sources(MdblistSource(identifiers=["42"])),
            minimum_items=1,
            sync_mode=SyncMode.APPEND,
        ),
    )
    assert (
        await manager.service.reader.get(identity)
    ).effective_sync_mode is SyncMode.APPEND


@pytest.mark.parametrize(
    "template",
    ["{title.__class__}", "{0}", "{index}", "{title!r}", "{title:>1000}", "{"],
)
async def test_sort_title_templates_reject_attribute_access_and_unbounded_formats(
    template: str,
) -> None:
    with pytest.raises(ValueError, match="sort_title_format"):
        CollectionGroupPolicy(sort_title_format=template)


async def test_inherited_format_overflow_is_refused(manager: Manager) -> None:
    await save_group(
        manager,
        "LongGroup",
        sort_title_format="Prefix_" + ("A" * 60) + "_{title}",
        summary_format="B" * 9900 + "_{title}",
    )
    with pytest.raises(RefusedError, match="at most 200 characters"):
        await created(manager, title="T" * 150, group="LongGroup")
    with pytest.raises(RefusedError, match="at most 10000 characters"):
        await created(manager, title="T" * 120, group="LongGroup")


async def test_group_policy_validation_errors(
    manager: Manager, keyed_config: Settings
) -> None:
    with pytest.raises(InvalidRequestError, match="A group needs a name"):
        await save_group(manager, "   ")
    with pytest.raises(InvalidRequestError, match="TMDB franchises are not available"):
        await save_group(
            manager,
            "ShowFranchises",
            generator=CollectionGenerator(
                dimension=SetDimension.FRANCHISE, library_ids=["1:shows"]
            ),
        )
    with pytest.raises(InvalidRequestError, match="ordered by Plex"):
        await save_group(
            manager,
            "SmartGenres",
            order_type=CollectionOrder.CUSTOM,
            generator=movie_set(SetDimension.GENRE, smart=True),
        )
    jellyfin_service = beside(manager, keyed_config)
    with pytest.raises(InvalidRequestError, match="Visibility and home promotion"):
        await save_group(jellyfin_service, "NonPlexGroup", visible_home=True)
    with pytest.raises(InvalidRequestError, match="need a library on a Plex server"):
        await save_group(
            jellyfin_service,
            "SmartJellyfin",
            generator=movie_set(SetDimension.GENRE, smart=True),
        )


async def test_sync_group_records_rule_errors(manager: Manager) -> None:
    await created(
        manager,
        library_rule(sources(MdblistSource(identifiers=["1234"]))),
        title="Will Fail",
        group="ErrorGroup",
    )
    manager.lists.failure = True
    res, _ = await group_sync(manager, "ErrorGroup")
    assert any("Will Fail" in line for line in errors(res))


async def test_group_apply_updates_inherited_templates_and_preserves_overrides(
    manager: Manager,
) -> None:
    await save_group(
        manager,
        "Charts",
        sort_title_format="01_{title}",
        summary_format="About {title}",
        visible_home=True,
    )
    inherited = await created(
        manager, library_rule(titles(11)), title="Inherited", group="Charts"
    )
    explicit = await created(
        manager,
        library_rule(
            titles(12),
            visible_home=False,
            sort_title_format="Custom sort",
            summary_format="Custom summary",
        ),
        title="Override",
        group="Charts",
    )
    await save_group(
        manager,
        "Charts",
        sort_title_format="02_{title}",
        summary_format="Updated {title}",
        visible_home=True,
    )
    # Saving writes only; the group's sync sends what its collections inherit.
    assert manager.provider.sent["1"].sort_title == "01_Inherited"
    [waiting] = (await manager.service.reader.get(inherited.id)).copies
    assert (waiting.state, waiting.reason) == (
        CopyState.BEHIND,
        "Changed since its last sync: summary, sort title",
    )
    assert not behind(await manager.service.reader.get(explicit.id))
    for _ in range(2):
        result, _ = await group_sync(manager, "Charts")
        assert not errors(result)
        assert result[JobOutcome.ADDED] + result[JobOutcome.UNCHANGED] == 2
        refreshed = await manager.service.reader.get(inherited.id)
        assert refreshed.sort_title == "02_Inherited"
        assert refreshed.summary == "Updated Inherited"
        assert manager.provider.sent["1"].visible_home is True
        override = await manager.service.reader.get(explicit.id)
        assert override.sort_title == "Custom sort"
        assert override.summary == "Custom summary"
        assert manager.provider.sent["2"].visible_home is False
        assert refreshed.member_ids == [manager.ids[0]]


async def test_rule_sync_resolves_changed_group_defaults_without_freezing_them(
    manager: Manager,
) -> None:
    detail = await created(
        manager, library_rule(titles(11)), title="Inherited", group="Shared"
    )
    assert manager.provider.sent["1"].visible_home is False
    await save_group(
        manager, "Shared", visible_home=True, order_type=CollectionOrder.TITLE_ASC
    )
    await manager.service.rules.sync(detail.id)
    refreshed = await manager.service.reader.get(detail.id)
    assert manager.provider.sent["1"].visible_home is True
    assert refreshed.order_type is CollectionOrder.TITLE_ASC
    assert refreshed.rule is not None
    assert refreshed.rule.visible_home is None
    await save_group(manager, "Shared", visible_home=False)
    await manager.service.rules.sync(detail.id)
    assert manager.provider.sent["1"].visible_home is False


async def test_group_sync_syncs_the_rest_and_reports_what_a_server_refused(
    manager: Manager,
) -> None:
    collections = [
        await created(manager, library_rule(titles(11)), title=title, group="Shared")
        for title in ("First", "Second")
    ]
    manager.provider.rejected_updates.add("1")
    await save_group(manager, "Shared", sort_title_format="01_{title}")
    result, _ = await group_sync(manager, "Shared")
    assert errors(result) == [
        "[Plex] Error First - not synced in Movies: Server refused this update"
    ]
    first = await manager.service.reader.get(collections[0].id)
    second = await manager.service.reader.get(collections[1].id)
    # The refused title is kept as chosen, so the next sync sends it again.
    assert (first.sort_title, second.sort_title) == ("01_First", "01_Second")


async def test_the_unmanaged_name_is_reserved(manager: Manager) -> None:
    identity = await create(manager)
    await edit(manager, identity, collection_group="Weekend")
    with pytest.raises(InvalidRequestError, match="reserved"):
        await save_group(manager, "unmanaged")
    with pytest.raises(InvalidRequestError, match="reserved"):
        await manager.service.groups.rename("Weekend", " UNMANAGED ")
    for invalid in (
        lambda: CollectionWrite(title="Saga", collection_group="Unmanaged"),
        lambda: CollectionGroupRename(name="unmanaged"),
        lambda: CollectionAdoptionRequest(group="Unmanaged"),
    ):
        with pytest.raises(ValidationError, match="reserved"):
            invalid()


async def test_group_sync_keeps_plexs_order_for_smart_members_under_a_custom_one(
    manager: Manager,
) -> None:
    regular, smart = [
        await created(
            manager,
            library_rule(
                where(FilterField.STUDIO, FilterOperator.IS, "Studio"),
                smart=title == "Smart",
            ),
            title=title,
            group="Mixed",
        )
        for title in ("Regular", "Smart")
    ]
    await save_group(manager, "Mixed", order_type=CollectionOrder.CUSTOM)

    result, _ = await group_sync(manager, "Mixed")

    assert not errors(result)
    assert (await manager.service.reader.get(regular.id)).order_type is (
        CollectionOrder.CUSTOM
    )
    assert (await manager.service.reader.get(smart.id)).order_type is not (
        CollectionOrder.CUSTOM
    )


async def test_movie_and_show_collections_share_one_group(manager: Manager) -> None:
    await save_group(manager, "Shared", sort_title_format="1_{title}")
    for title, library_id, criteria in (
        ("Films", "1:movies", titles(11)),
        (
            "Series",
            "1:shows",
            where(FilterField.TITLE, FilterOperator.IS, "Anime Series"),
        ),
    ):
        await created(
            manager, library_rule(criteria, library_id), title=title, group="Shared"
        )

    assert "Shared" in await manager.service.groups.names()
    assert {sent.sort_title for sent in manager.provider.sent.values()} == {
        "1_Films",
        "1_Series",
    }
    result, _ = await group_sync(manager, "Shared")
    assert not errors(result)
    assert {
        tuple(row.media_types)
        for row in await manager.service.reader.listed()
        if row.collection_group == "Shared"
    } == {(MediaType.MOVIE,), (MediaType.SHOW,)}


async def test_a_group_takes_a_sort_every_collection_it_holds_can_use(
    manager: Manager,
) -> None:
    only_movies = CollectionOrder.DURATION_DESC
    await created(manager, library_rule(titles(11)), title="Long films")

    # Shows have no Plex duration sort, but this group holds only movies.
    await save_group(manager, "Films", order_type=only_movies)

    # A group that could come to hold either offers what both can use.
    with pytest.raises(InvalidRequestError, match="can order"):
        await save_group(manager, "Empty", order_type=only_movies)


async def test_a_group_is_checked_against_the_servers_of_what_it_holds(
    manager: Manager, keyed_config: Settings
) -> None:
    both = await with_jellyfin(manager, keyed_config)
    await save(both, library_rule(titles(11), "2:movies"))

    with pytest.raises(InvalidRequestError, match="require Plex"):
        await save_group(both, "Films", collection_mode=CollectionMode.HIDE_ITEMS)


async def test_a_group_waits_for_what_runs_on_the_collections(manager: Manager) -> None:
    groups = manager.service.groups

    await waits_for(manager.asset_locks, COLLECTIONS_LOCK, save_group(manager, "Films"))
    await waits_for(
        manager.asset_locks, COLLECTIONS_LOCK, groups.rename("Films", "Movies")
    )

    assert await groups.names() == ["Movies"]
