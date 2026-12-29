"""Creating, editing and removing one collection."""

lazy from collections.abc import Callable, Coroutine
lazy from datetime import UTC, datetime
lazy from typing import Any
lazy from unittest.mock import AsyncMock

lazy import pytest
lazy from pydantic import ValidationError

lazy from overture.collection_rules.formats import InvalidFormatError
lazy from overture.config import Settings
lazy from overture.db.ledger import (
    read_asset,
    select_art,
)
lazy from overture.db.models.media_collection import MediaCollection
lazy from overture.db.session import Database
lazy from overture.domain import (
    SMART_CUSTOM_ORDER,
    AssetStatus,
    CollectionFiltering,
    CollectionKind,
    CollectionMode,
    CollectionOrder,
    CollectionPosterStyle,
    FilterField,
    FilterOperator,
    MediaType,
    ServerAsset,
    ServerType,
    TmdbChart,
)
lazy from overture.media_servers.errors import MediaServerError
lazy from overture.repositories.collection_items import (
    CollectionItemRepository,
)
lazy from overture.repositories.collections import CollectionRepository
lazy from overture.schemas.collections import (
    CollectionGroupPolicy,
    CollectionLibraryCriteria,
    CollectionMembersUpdate,
    CollectionRead,
    CollectionRuleWrite,
    CollectionWrite,
    SetCollectionThemeRequest,
)
lazy from overture.schemas.criteria import (
    RadarrTagSource,
    SonarrTagSource,
    TmdbChartSource,
    TmdbCollectionSource,
)
lazy from overture.schemas.removal import AssetRemoval
lazy from overture.services.collection_policy.locks import (
    COLLECTIONS_LOCK,
    collection_lock,
)
lazy from overture.services.collections.access import CollectionAccess
lazy from overture.services.collections.sources import (
    SourceResolver,
)
lazy from overture.services.collections.validation import CollectionValidator
lazy from overture.services.downloads.queue import JobTarget
lazy from overture.services.needs import AssetNeeds
lazy from overture.utils.art_urls import PublicArtUrl
lazy from overture.utils.errors import ConflictError, InvalidRequestError, UpstreamError
lazy from tests.helpers.asset_run_helpers import enable_catalog
lazy from tests.helpers.collection_fakes import (
    FakeArrClient,
    Manager,
    beside,
    where,
)
lazy from tests.helpers.collection_helpers import (
    behind,
    copy_id,
    library_rule,
    sources,
    spanning_rule,
    titles,
)
lazy from tests.helpers.collection_workflows import (
    MOVIE_AND_SHOW,
    RefusedError,
    choose,
    chosen,
    create,
    created,
    delete_group,
    edit,
    members,
    rewriting,
    run_bulk,
    save,
    save_group,
    stored,
    synced,
    with_jellyfin,
)
lazy from tests.helpers.factories import catalog_entry, seed_asset
lazy from tests.helpers.runtime_helpers import (
    NoopProviderRegistry,
    queued_targets,
)
lazy from tests.helpers.waits import waits_for


@pytest.mark.parametrize("status", [404, 403, 500])
async def test_delete_handles_only_an_already_absent_server_collection(
    manager: Manager, database: Database, monkeypatch: pytest.MonkeyPatch, status: int
) -> None:
    identity = await create(manager)
    request = AsyncMock(
        side_effect=MediaServerError("Unavailable", upstream_status_code=status)
    )
    monkeypatch.setattr(manager.provider.collections, "delete", request)
    if status == 404:
        await manager.service.editor.delete(identity)
    else:
        with pytest.raises(UpstreamError, match="Unavailable"):
            await manager.service.editor.delete(identity)
    async with database.read_session() as session:
        assert (await CollectionRepository(session).get(identity) is None) is (
            status == 404
        )
        assert (
            len(
                await CollectionItemRepository(session).library_items(
                    MediaType.MOVIE, "1:movies"
                )
            )
            == 3
        )


async def test_deleting_a_collection_cancels_its_own_downloads_only(
    manager: Manager, database: Database
) -> None:
    gone, kept = [
        (await save(manager, title=title, rule=library_rule(titles(11)))).id
        for title in ("Gone", "Kept")
    ]
    async with database.write_session() as session:
        for identity in (gone, kept):
            manager.downloads.queue_job(
                session,
                JobTarget(ServerAsset.THEME, "abcDEF12345", collection_id=identity),
                "Theme",
            )

    await manager.service.editor.delete(gone)

    left = queued_targets(manager.downloads)
    assert [target.collection_id for target in left] == [kept]


async def test_delete_from_server_preserves_configuration(
    manager: Manager, database: Database
) -> None:
    identity = await create(manager)
    await manager.service.editor.delete(identity, target="server")
    assert manager.provider.deleted == ["1"]
    async with database.read_session() as session:
        repo = CollectionRepository(session)
        row = await repo.get(identity)
        assert row is not None
        assert copy_id(row) is None
        assert row.child_count == 0
        assert await repo.rule(identity) is not None
        assert (
            len(
                await CollectionItemRepository(session).library_items(
                    MediaType.MOVIE, "1:movies"
                )
            )
            == 3
        )
    await manager.service.rules.sync(identity)
    async with database.read_session() as session:
        row = await CollectionRepository(session).get(identity)
        assert row is not None
        assert copy_id(row) is not None


async def test_create_edit_order_and_delete_preserve_media(
    manager: Manager, database: Database
) -> None:
    identity = await create(manager)
    detail = await choose(
        manager,
        identity,
        title="Renamed",
        sort_title_format="!Saga",
        summary_format="Summary",
        collection_mode=CollectionMode.HIDE_ITEMS,
        visible_home=True,
    )
    assert (detail.title, detail.sort_title, detail.summary) == (
        "Renamed",
        "!Saga",
        "Summary",
    )
    detail = await manager.service.editor.set_members(
        identity,
        CollectionMembersUpdate(
            member_ids=list(reversed(manager.ids)), order_type=CollectionOrder.CUSTOM
        ),
    )
    assert detail.member_ids == list(reversed(manager.ids))
    assert (behind(detail), manager.provider.members["1"]) == (
        True,
        ["m0", "m1", "m2"],
    )
    await edit(
        manager,
        identity,
        rule=library_rule(sources(TmdbCollectionSource(collection_id=10))),
    )
    async with rewriting(manager, identity) as row:
        select_art(
            row,
            ServerAsset.POSTER,
            PublicArtUrl("https://example.test/poster.jpg"),
            poster_style=CollectionPosterStyle.INDIVIDUAL,
        )
    await manager.service.editor.delete(identity)
    assert manager.provider.deleted == ["1"]
    async with database.read_session() as session:
        assert await session.get(MediaCollection, identity) is None
        assert await CollectionRepository(session).rule(identity) is None
        assert (
            len(
                await CollectionItemRepository(session).library_items(
                    MediaType.MOVIE, "1:movies"
                )
            )
            == 3
        )
    assert manager.publisher.events[-1][0] == "collections.changed"


async def test_edits_say_whether_the_titles_a_collection_links_changed(
    manager: Manager,
) -> None:
    identity = await create(manager)

    def titles() -> bool:
        event, payload = manager.publisher.events[-1]
        assert event == "collection.updated"
        return payload["titles"]

    await edit(manager, identity, title="Renamed")
    assert not titles()
    await manager.service.editor.set_members(
        identity,
        CollectionMembersUpdate(
            member_ids=list(reversed(manager.ids)), order_type=CollectionOrder.CUSTOM
        ),
    )
    assert titles()
    franchise = library_rule(sources(TmdbCollectionSource(collection_id=10)))
    await edit(manager, identity, rule=franchise)
    assert titles()
    await edit(manager, identity, rule=franchise)
    assert not titles()


@pytest.mark.parametrize("ids", [[999], [1, 1]])
async def test_invalid_members_never_reach_the_server(
    manager: Manager, ids: list[int]
) -> None:
    identity = await create(manager)
    before = list(manager.provider.members["1"])
    with pytest.raises(InvalidRequestError, match="distinct active"):
        await manager.service.editor.set_members(
            identity,
            CollectionMembersUpdate(member_ids=ids, order_type=CollectionOrder.CUSTOM),
        )
    assert manager.provider.members["1"] == before


async def test_create_validates_library_and_duplicate_titles(manager: Manager) -> None:
    with pytest.raises(RefusedError, match="servers' libraries"):
        await created(manager, library_rule(titles(11), "1:other"))
    await create(manager)
    with pytest.raises(RefusedError, match="already has a collection titled"):
        await create(manager)
    assert manager.provider.created == ["Saga"]


async def test_renaming_a_collection_to_a_title_its_library_has_is_refused(
    manager: Manager,
) -> None:
    await create(manager)
    other = (await created(manager, title="Other")).id

    with pytest.raises(ConflictError, match="already has a collection titled"):
        await edit(manager, other, title="saga")

    assert (await manager.service.reader.get(other)).title == "Other"


async def test_explicit_identity_survives_membership_changes(manager: Manager) -> None:
    identity = await create(manager)
    detail = await manager.service.reader.get(identity)
    assert detail.tmdb_collection_id is None
    await edit(manager, identity, tmdb_collection_id=99)
    detail = await manager.service.editor.set_members(
        identity,
        CollectionMembersUpdate(
            member_ids=manager.ids, order_type=CollectionOrder.RELEASE_ASC
        ),
    )
    assert detail.tmdb_collection_id == 99
    detail = await edit(manager, identity, title="Renamed")
    assert detail.tmdb_collection_id == 99
    detail = await edit(
        manager,
        identity,
        tmdb_collection_id=None,
    )
    assert detail.tmdb_collection_id is None


async def test_creation_resolves_a_dynamic_rule_and_saves_it_with_identity(
    manager: Manager,
) -> None:
    detail = await created(
        manager,
        library_rule(sources(TmdbCollectionSource(collection_id=10))),
        title="Dynamic",
    )
    assert detail.tmdb_collection_id == 10
    assert [member.tmdb_id for member in await members(manager, detail)] == [11, 12]
    assert detail.rule is not None
    assert detail.rule.libraries[0].criteria == sources(
        TmdbCollectionSource(collection_id=10)
    )


async def test_a_collection_reads_the_same_in_the_list_and_on_its_own(
    manager: Manager,
) -> None:
    """Clients put a saved collection's detail in the list in place of its row."""
    await save_group(manager, "Films", home_order=7)
    detail = await created(manager)
    async with rewriting(manager, detail.id) as row:
        seed_asset(
            row,
            ServerAsset.POSTER,
            url="https://image.tmdb.org/t/p/original/a.jpg",
            poster_style=CollectionPosterStyle.INDIVIDUAL,
            file_hash="hash",
            fingerprint="a" * 64,
            width=1000,
            height=1000,
        )
        row.server_added_at = datetime(2024, 5, 1, tzinfo=UTC)
    (listed,) = await manager.service.reader.listed()
    alone = await manager.service.reader.get(detail.id)
    poster = listed.assets.poster
    assert (poster.width, poster.height, poster.source) == (1000, 1000, "tmdb")
    assert (listed.home_order, listed.has_incorrect_aspect_ratio) == (7, True)
    assert listed.server_added_at == datetime(2024, 5, 1, tzinfo=UTC)
    # It has a poster and still wants a background.
    assert listed.art_status is AssetStatus.PARTIAL
    assert listed.last_rule_sync is not None
    assert (
        CollectionRead.model_validate(
            alone.model_dump(include=set(CollectionRead.model_fields))
        )
        == listed
    )


async def test_non_plex_option_validation(
    manager: Manager, keyed_config: Settings
) -> None:
    jellyfin_service = beside(manager, keyed_config)
    identity = (await created(jellyfin_service, title="Box set")).id

    with pytest.raises(InvalidRequestError, match="can order collections"):
        await jellyfin_service.service.editor.set_members(
            identity,
            CollectionMembersUpdate(member_ids=[1], order_type=CollectionOrder.CUSTOM),
        )

    with pytest.raises(InvalidRequestError, match="can order collections"):
        await choose(
            jellyfin_service,
            identity,
            title="Rated",
            order_type=CollectionOrder.PLAYS_DESC,
        )

    choices: tuple[dict[str, Any], ...] = (
        {"visible_home": True},
        {"visible_shared": True},
        {"visible_library": True},
        {"collection_mode": CollectionMode.HIDE},
        {"collection_filtering": CollectionFiltering.ADMIN},
    )
    for choice in choices:
        with pytest.raises(InvalidRequestError, match="Visibility and home promotion"):
            await choose(jellyfin_service, identity, **choice)


async def test_rules_accept_only_what_the_server_and_library_offer(
    manager: Manager, keyed_config: Settings
) -> None:
    movies = await create(manager)
    shows = (
        await created(manager, library_rule(titles(11), "1:shows"), title="Anime")
    ).id
    for collection, library_id, source, message in (
        (shows, "1:shows", RadarrTagSource(tags=["4k"]), "movies only"),
        (shows, "1:shows", TmdbCollectionSource(collection_id=10), "movies only"),
        (movies, "1:movies", SonarrTagSource(tags=["anime"]), "shows only"),
    ):
        with pytest.raises(InvalidRequestError, match=message):
            await edit(
                manager, collection, rule=library_rule(sources(source), library_id)
            )
    with pytest.raises(InvalidRequestError, match="only available in Plex smart"):
        await edit(
            manager,
            movies,
            rule=library_rule(where(FilterField.AGE_RATING, FilterOperator.GTE, 16)),
        )
    with pytest.raises(InvalidRequestError, match="is not available for shows on Plex"):
        await edit(
            manager,
            shows,
            rule=library_rule(
                where(FilterField.DIRECTOR, FilterOperator.IS, "Someone"), "1:shows"
            ),
        )

    jellyfin = beside(manager, keyed_config)
    box_set = (await created(jellyfin, title="Box set")).id
    genre = where(FilterField.GENRE, FilterOperator.IS, "Action")
    with pytest.raises(InvalidRequestError, match="need a library on a Plex server"):
        await edit(
            jellyfin,
            box_set,
            rule=library_rule(genre, smart=True, order_type=CollectionOrder.TITLE_ASC),
        )
    with pytest.raises(
        InvalidRequestError, match="Unplayed is not available for movies on Jelly"
    ):
        await edit(
            jellyfin,
            box_set,
            rule=library_rule(where(FilterField.UNPLAYED, FilterOperator.IS, True)),
        )


async def test_a_collections_kind_is_what_its_saved_criteria_ask_for(
    manager: Manager, keyed_config: Settings
) -> None:
    identity = await create(manager)
    action = where(FilterField.GENRE, FilterOperator.IS, "Action")
    picked = CollectionMembersUpdate(
        member_ids=manager.ids[:1], order_type=CollectionOrder.CUSTOM
    )

    edited = await edit(manager, identity, rule=library_rule(action, smart=True))

    assert edited.kind is CollectionKind.SMART
    with pytest.raises(InvalidRequestError, match="controlled by their criteria"):
        await manager.service.editor.set_members(identity, picked)

    # It stays so where the sync reaches only a server without filters.
    both = await with_jellyfin(manager, keyed_config)
    rule = spanning_rule({"1:movies": action, "2:movies": action}, smart=True)
    await edit(both, identity, rule=rule)
    await beside(manager, keyed_config, both.provider).service.rules.sync(identity)
    assert (await stored(manager, identity)).kind is CollectionKind.SMART

    edited = await edit(manager, identity, rule=library_rule(action))

    assert edited.kind is CollectionKind.REGULAR
    await manager.service.editor.set_members(identity, picked)


async def test_an_order_only_smart_collections_have_needs_one(
    manager: Manager, keyed_config: Settings
) -> None:
    both = await with_jellyfin(manager, keyed_config)
    anime = where(FilterField.GENRE, FilterOperator.IS, "Animation")
    newest = CollectionOrder.EPISODE_ADDED_DESC

    saved = await save(
        both, library_rule(anime, "1:shows", smart=True, order_type=newest)
    )

    assert saved.order_type is newest
    await both.service.rules.sync(saved.id)
    assert manager.provider.sent["1"].order is newest
    again = await run_bulk(both, "set_order", [saved.id], order_type=newest)
    assert not again.errors
    regular = await save(both, library_rule(anime, "1:shows"), title="Regular")
    refused = await run_bulk(both, "set_order", [regular.id], order_type=newest)
    assert "None of the media servers can" in refused.errors[regular.id]
    with pytest.raises(InvalidRequestError, match="None of the media servers can"):
        await edit(
            both, saved.id, rule=library_rule(anime, "1:shows", order_type=newest)
        )


async def test_formatted_options(manager: Manager) -> None:
    identity = await create(manager)

    # Valid sort_title_format
    updated = await choose(
        manager,
        identity,
        title="Star Wars",
        collection_group="Sci-Fi",
        sort_title_format="+1_{title}",
    )
    assert updated.sort_title == "+1_Star Wars"

    # Too long sort_title_format
    with pytest.raises(InvalidFormatError):
        await choose(
            manager,
            identity,
            title="A" * 150,
            collection_group="B" * 60,
            sort_title_format="{title}_{group}",
        )
    # A refused save changes nothing.
    assert await manager.service.reader.get(identity) == updated

    # Valid summary_format
    updated_summary = await choose(
        manager,
        identity,
        collection_group="Films",
        summary_format="{title} complete saga",
    )
    assert updated_summary.summary == "Star Wars complete saga"

    # Too long summary_format
    with pytest.raises(InvalidFormatError):
        await choose(
            manager,
            identity,
            title="A" * 200,
            summary_format="X" * 9900 + "{title}",
        )


async def test_summary_source_is_not_replaced_by_its_rendered_template(
    manager: Manager,
) -> None:
    identity = await create(manager)
    async with rewriting(manager, identity) as row:
        row.summary_source = "Original overview"
    for _ in range(2):
        result = await choose(
            manager,
            identity,
            summary_format="{title}: {summary}",
        )
        assert result.summary == "Saga: Original overview"


async def test_a_summary_names_the_season_the_collection_is_shown_in(
    manager: Manager,
) -> None:
    detail = await save(
        manager,
        chosen(
            manager,
            active_start_mmdd="12-01",
            active_end_mmdd="12-26",
            summary_format="{start_date} to {end_date}",
        ),
    )

    assert detail.summary == "12-01 to 12-26"


async def test_a_saved_collection_stays_off_the_server_until_synced(
    manager: Manager,
) -> None:
    saved = await save(manager, library_rule(titles(11)), title="Draft")
    assert (saved.withheld, behind(saved)) == (True, True)
    assert manager.provider.created == []

    detail = await synced(manager, saved.id)
    assert manager.provider.created == ["Draft"]
    assert (detail.withheld, behind(detail)) == (False, False)


async def test_saved_edits_wait_for_sync(manager: Manager) -> None:
    identity = await create(manager)
    await edit(manager, identity, title="Renamed")
    detail = await manager.service.editor.set_members(
        identity,
        CollectionMembersUpdate(
            member_ids=list(reversed(manager.ids)), order_type=CollectionOrder.CUSTOM
        ),
    )
    assert (detail.title, behind(detail)) == ("Renamed", True)
    assert detail.member_ids == list(reversed(manager.ids))
    assert manager.provider.members["1"] == ["m0", "m1", "m2"]
    assert manager.provider.sent["1"].title == "Saga"

    detail = await synced(manager, identity)
    assert sorted(manager.provider.members["1"]) == ["m0", "m1", "m2"]
    assert manager.provider.sent["1"].title == "Renamed"
    assert not behind(detail)


async def test_each_library_is_validated_against_what_it_holds(
    manager: Manager,
) -> None:
    with pytest.raises(RefusedError, match="movies only"):
        await created(
            manager,
            spanning_rule(
                {
                    "1:movies": titles(11),
                    "1:shows": sources(RadarrTagSource(tags=["4k"])),
                }
            ),
            title="Everything",
        )
    with pytest.raises(ValidationError, match="one set of criteria"):
        CollectionRuleWrite(
            libraries=[
                CollectionLibraryCriteria(
                    library_id="1:movies",
                    criteria=titles(11),
                ),
                CollectionLibraryCriteria(
                    library_id="1:movies",
                    criteria=titles(12),
                ),
            ]
        )


async def test_monitoring_tells_clients_the_collection_changed(
    manager: Manager,
) -> None:
    identity = await create(manager)
    manager.publisher.events.clear()

    await manager.service.editor.set_monitored(identity, monitored=False)

    assert manager.publisher.events == [
        ("collection.updated", {"collection_id": identity, "titles": False})
    ]


async def test_collection_mutations_keep_ledger_needs_and_deliveries_current(
    manager: Manager, database: Database
) -> None:
    await save_group(manager, "Minimal", backgrounds=False, themes=False)
    created_detail = await save(manager, title="Minimal Saga", group="Minimal")
    assert created_detail.assets.background.needed is False
    assert created_detail.assets.background.status is AssetStatus.COMPLETE
    assert created_detail.assets.theme.needed is False
    assert created_detail.assets.theme.status is AssetStatus.COMPLETE

    moved = await edit(manager, created_detail.id, collection_group="Other")
    assert moved.assets.background.needed is True
    assert moved.assets.theme.needed is True

    # Moving back and deleting the group re-evaluates inherited needs.
    await edit(manager, created_detail.id, collection_group="Minimal")
    assert (
        await manager.service.reader.get(created_detail.id)
    ).assets.theme.needed is False
    await delete_group(manager, "Minimal", collections="move", group="Films")
    after_group_delete = await manager.service.reader.get(created_detail.id)
    assert after_group_delete.assets.background.needed is True
    assert after_group_delete.assets.theme.needed is True

    # Withholding removes delivery targets at once.
    synced_detail = await synced(manager, created_detail.id)
    assert len(synced_detail.assets.poster.deliveries) == 1
    await manager.service.editor.delete(created_detail.id, target="server")
    withheld = await manager.service.reader.get(created_detail.id)
    assert withheld.assets.poster.deliveries == []

    # Orphaning clears non-lead copies and former group policy on the ledger.
    await save_group(manager, "Themeless", themes=False)
    spanned = await created(
        manager, MOVIE_AND_SHOW, title="Everything", group="Themeless"
    )
    assert spanned.assets.theme.needed is False
    orphaned = await manager.service.adoption.orphan(spanned.id)
    assert orphaned.assets.theme.needed is True
    assert orphaned.assets.theme.status is AssetStatus.MISSING
    async with database.read_session() as session:
        row = await CollectionRepository(session).get(spanned.id)
        assert row is not None
        assert [
            delivery.server_item_id
            for delivery in read_asset(row, ServerAsset.POSTER).deliveries
        ] == ["2"]


async def test_choices_no_server_can_keep_are_refused(
    manager: Manager, keyed_config: Settings
) -> None:
    registry = NoopProviderRegistry(manager.provider)
    access = CollectionAccess(
        database=manager.database,
        provider_registry=registry,
        publisher=manager.publisher,
        asset_locks=manager.asset_locks,
        app_config=keyed_config,
        needs=AssetNeeds(database=manager.database, provider_registry=registry),
    )
    validator = CollectionValidator(
        access=access,
        sources=SourceResolver(
            database=manager.database,
            tmdb=manager.tmdb,
            mdblist=manager.lists,
            radarr=manager.radarr,
            sonarr=FakeArrClient(2, "anime"),
            app_config=keyed_config,
        ),
    )
    negated = where(FilterField.RESOLUTION, FilterOperator.IS_NOT, "1080")
    with pytest.raises(InvalidRequestError, match="in Plex smart collections"):
        validator.criteria("1:movies", MediaType.MOVIE, negated, smart=True)
    with pytest.raises(InvalidRequestError, match="TMDB has no now playing chart"):
        validator.criteria(
            "1:shows",
            MediaType.SHOW,
            sources(TmdbChartSource(chart=TmdbChart.NOW_PLAYING)),
            smart=False,
        )
    with pytest.raises(InvalidRequestError, match=SMART_CUSTOM_ORDER):
        validator.display(
            CollectionGroupPolicy(order_type=CollectionOrder.CUSTOM),
            [MediaType.MOVIE],
            smart=True,
            servers=[ServerType.PLEX],
        )
    with pytest.raises(InvalidRequestError, match="of the collection's media type"):
        await access.libraries.library_items("1:shows", MediaType.MOVIE)


async def test_a_franchise_names_a_collection_of_movies_only(manager: Manager) -> None:
    with pytest.raises(RefusedError, match="movies only"):
        await save(
            manager,
            library_rule(titles(11), "1:shows"),
            title="Shows",
            tmdb_collection_id=10,
        )


async def test_a_rule_saved_with_a_move_follows_the_group_it_moves_to(
    manager: Manager,
) -> None:
    detail = await created(manager, group="Long")
    # Shows have no duration to sort by.
    await save_group(manager, "Long", order_type=CollectionOrder.DURATION_DESC)
    shows = library_rule(titles(11), "1:shows")
    with pytest.raises(InvalidRequestError, match="order collections this way"):
        await edit(manager, detail.id, rule=shows)

    await edit(manager, detail.id, rule=shows, collection_group="Shows")

    with pytest.raises(InvalidRequestError, match="order collections this way"):
        await edit(
            manager, detail.id, rule=shows, collection_group="Long", title="Renamed"
        )
    kept = await manager.service.reader.get(detail.id)
    assert (kept.collection_group, kept.title) == ("Shows", "Saga")


async def test_a_collection_renamed_keeps_the_order_chosen_for_it(
    manager: Manager,
) -> None:
    identity = (
        await created(manager, chosen(manager, order_type=CollectionOrder.TITLE_ASC))
    ).id

    renamed = await edit(manager, identity, title="Renamed")

    assert renamed.order_type is CollectionOrder.TITLE_ASC


async def _rename(manager: Manager, identity: int) -> None:
    await edit(manager, identity, title="Renamed")


async def _delete(manager: Manager, identity: int) -> None:
    await manager.service.editor.delete(identity)


async def _set_members(manager: Manager, identity: int) -> None:
    body = CollectionMembersUpdate(
        member_ids=manager.ids[:1], order_type=CollectionOrder.CUSTOM
    )
    await manager.service.editor.set_members(identity, body)


async def _delete_group(manager: Manager, _: int) -> None:
    await delete_group(manager, "Films", collections="both")


@pytest.mark.parametrize("listing", [True, False], ids=["listing", "its own"])
@pytest.mark.parametrize("change", [_rename, _delete, _set_members, _delete_group])
async def test_a_change_waits_for_what_runs_on_the_collection(
    manager: Manager,
    change: Callable[[Manager, int], Coroutine[Any, Any, None]],
    *,
    listing: bool,
) -> None:
    identity = await create(manager)
    lock = COLLECTIONS_LOCK if listing else collection_lock(identity)

    await waits_for(manager.asset_locks, lock, change(manager, identity))


async def test_a_sets_collection_is_made_once_other_saves_are_checked(
    manager: Manager,
) -> None:
    body = CollectionWrite(
        title="1990s", collection_group="Decades", rule=library_rule(titles(11))
    )

    await waits_for(
        manager.asset_locks,
        COLLECTIONS_LOCK,
        manager.service.editor.create(body, generated_value="1990"),
    )

    [made] = await manager.service.reader.listed()
    assert made.title == "1990s"


@pytest.mark.parametrize("placed", [True, False], ids=["queued", "kept for later"])
async def test_a_theme_waits_for_what_runs_on_the_collection(
    manager: Manager, *, placed: bool
) -> None:
    identity = await (create(manager) if placed else _unplaced(manager))
    themes = manager.service.themes
    lock = collection_lock(identity)
    chosen_theme = SetCollectionThemeRequest(youtube_id="t" * 11)

    await waits_for(manager.asset_locks, lock, themes.queue(identity, chosen_theme))
    await waits_for(
        manager.asset_locks, lock, themes.remove(identity, AssetRemoval(forget=True))
    )


async def _unplaced(manager: Manager) -> int:
    """A collection no sync has put on a server yet."""
    return (await save(manager)).id


async def test_a_collection_reads_with_what_overturedb_has_of_it(
    manager: Manager, database: Database
) -> None:
    identity = await create(manager)
    async with database.write_session() as session:
        session.add(
            catalog_entry(
                "collection",
                tmdb_id=10,
                title="Saga",
                youtube_id_overturedb="o" * 11,
                youtube_id_themerrdb="t" * 11,
            )
        )
        await enable_catalog(session)
    await edit(manager, identity, tmdb_collection_id=10)

    detail = await manager.service.reader.get(identity)

    assert detail.catalog_entry_key == "tmdb-10"
    assert (detail.youtube_id_overturedb, detail.youtube_id_themerrdb) == (
        "o" * 11,
        "t" * 11,
    )
