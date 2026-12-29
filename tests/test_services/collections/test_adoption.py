"""Adopting what a server made, and orphaning what Overture manages."""

lazy from typing import Any

lazy import pytest
lazy from pydantic import ValidationError
lazy from sqlmodel import col, update

lazy from overture.db.ledger import (
    read_asset,
)
lazy from overture.db.models.media_collection import MediaCollection
lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.session import Database
lazy from overture.domain import (
    CollectionKind,
    CollectionOrder,
    FilterField,
    FilterOperator,
    MediaType,
    ServerAsset,
)
lazy from overture.repositories.collection_items import (
    CollectionItem,
)
lazy from overture.repositories.collections import CollectionRepository
lazy from overture.schemas.collections import (
    BulkCollectionOperation,
    CollectionAdoptionRequest,
    CollectionRuleWrite,
)
lazy from overture.schemas.criteria import (
    FieldCondition,
    FilterGroup,
    SourceCondition,
    TmdbCollectionSource,
    TmdbItemSource,
)
lazy from overture.services.collections.criteria import CriteriaContext, evaluate
lazy from overture.services.collections.rules import member_criteria
lazy from overture.utils.errors import (
    ConflictError,
    InvalidRequestError,
)
lazy from overture.utils.time import utc_now
lazy from tests.helpers.collection_fakes import (
    Manager,
    where,
)
lazy from tests.helpers.collection_helpers import (
    behind,
    library_rule,
    sources,
    stored_collection,
    titles,
)
lazy from tests.helpers.collection_workflows import (
    MOVIE_AND_SHOW,
    adopt,
    create,
    create_unmanaged,
    created,
    edit,
    rewriting,
    run_bulk,
    save_group,
    synced,
    unmanage,
)
lazy from tests.helpers.runtime_helpers import (
    row_id,
)
lazy from tests.helpers.term_helpers import holding


async def test_adoption_puts_an_unmanaged_collection_in_its_group(
    manager: Manager,
) -> None:
    identity = await create_unmanaged(manager)
    unmanaged = await manager.service.reader.get(identity)
    assert unmanaged.tmdb_collection_id is None
    # An unmanaged collection is in no stored group, even if it names one;
    # Films is where the helper first made it.
    assert await manager.service.groups.names() == ["Films"]

    detail = await adopt(manager, identity, "Sagas")

    assert await manager.service.groups.names() == ["Films", "Sagas"]
    assert detail.collection_group == "Sagas"
    assert detail.rule is not None
    # Every member belongs to TMDB collection 10, which becomes its source.
    assert detail.rule.libraries[0].criteria == FilterGroup(
        mode="all",
        conditions=[SourceCondition(source=TmdbCollectionSource(collection_id=10))],
    )
    assert detail.member_ids == manager.ids
    assert detail.tmdb_collection_id == 10
    with pytest.raises(ConflictError, match="already manages"):
        await adopt(manager, identity, "Films")


async def test_a_refused_adoption_leaves_the_collection_as_it_was(
    manager: Manager, database: Database
) -> None:
    await created(manager, title="Long", group="Long")
    await save_group(manager, "Long", order_type=CollectionOrder.DURATION_DESC)
    identity = (await created(manager, library_rule(titles(11), "1:shows"))).id
    await unmanage(manager, identity)
    async with database.write_session() as session:
        # Named by its title, the show keeps no order of a list.
        await session.exec(
            update(MediaItem)
            .where(col(MediaItem.media_type) == MediaType.SHOW)
            .values(tmdb_id=None)
        )
    before = await manager.service.reader.get(identity)

    with pytest.raises(InvalidRequestError, match="order collections this way"):
        await adopt(manager, identity, "Long")

    assert await manager.service.reader.get(identity) == before


async def test_an_adopted_collection_waits_for_a_sync_to_send_its_settings(
    manager: Manager,
) -> None:
    await save_group(manager, "Films", sort_title_format="{group} {title}")
    identity = await create_unmanaged(manager)

    detail = await adopt(manager, identity, "Films")

    assert behind(detail)
    assert not behind(await synced(manager, identity))


async def test_adopting_a_smart_collection_keeps_its_plex_filter(
    manager: Manager, database: Database
) -> None:
    action = where(FilterField.GENRE, FilterOperator.IS, "Action")
    manager.provider.choices = {"genre": [("12", "Action")]}
    made = await created(
        manager,
        library_rule(
            action, smart=True, order_type=CollectionOrder.ADDED_DESC, limit=25
        ),
        title="Recent action",
    )
    async with database.write_session() as session:
        await session.delete(await CollectionRepository(session).rule(made.id))

    detail = await adopt(manager, made.id, "Films")

    assert detail.rule is not None
    assert detail.rule.smart
    assert (detail.rule.order_type, detail.rule.limit) == (
        CollectionOrder.ADDED_DESC,
        25,
    )
    assert detail.rule.libraries[0].criteria == where(
        FilterField.GENRE, FilterOperator.IS, "Action"
    )


async def test_adoption_names_members_that_share_no_franchise(
    manager: Manager, database: Database
) -> None:
    identity = await create_unmanaged(manager)
    async with database.write_session() as session:
        item = await session.get(MediaItem, manager.ids[-1])
        assert item is not None
        item.tmdb_collection_id = 20
        session.add(item)

    detail = await adopt(manager, identity, "Films")

    assert detail.rule is not None
    assert detail.rule.libraries[0].criteria == sources(
        TmdbItemSource(tmdb_ids=[11 + index for index in range(len(manager.ids))])
    )
    assert detail.tmdb_collection_id is None


def test_adoption_names_members_by_tmdb_then_tvdb_then_imdb_then_title() -> None:
    members = [
        holding(
            MediaItem(id=1, media_type=MediaType.SHOW, title="A", tmdb_id=7, tvdb_id=70)
        ),
        holding(
            MediaItem(
                id=2, media_type=MediaType.SHOW, title="B", tvdb_id=80, imdb_id="tt8"
            )
        ),
        holding(MediaItem(id=3, media_type=MediaType.SHOW, title="C", imdb_id="tt9")),
        holding(MediaItem(id=4, media_type=MediaType.SHOW, title="D")),
    ]
    row = MediaCollection(title="Saga")

    criteria = member_criteria(row, members, franchise=None)

    assert criteria == FilterGroup(
        mode="any",
        conditions=[
            SourceCondition(source=TmdbItemSource(tmdb_ids=[7])),
            FieldCondition(field=FilterField.TVDB_ID, value="80"),
            FieldCondition(field=FilterField.IMDB_ID, value="tt9"),
            FieldCondition(field=FilterField.TITLE, value="D"),
        ],
    )
    context = CriteriaContext(sources={}, collections={}, now=utc_now())
    by_ids = FilterGroup(mode="any", conditions=criteria.conditions[1:])
    assert evaluate(members, by_ids, context) == members[1:]


def test_adoption_criteria_name_a_collection_larger_than_one_source_holds() -> None:
    def holding_movie(identity: int, **ids: Any) -> CollectionItem:
        return holding(
            MediaItem(
                id=identity, media_type=MediaType.MOVIE, title=f"M{identity}", **ids
            )
        )

    row = MediaCollection(title="Large")
    tagged = [holding_movie(n, tmdb_id=n) for n in range(1, 1253)]
    untagged = [holding_movie(n, imdb_id=f"tt{n}") for n in range(2000, 2150)]

    criteria = member_criteria(row, [*tagged, *untagged], franchise=None)

    sources = criteria.source_conditions()
    named = [
        tmdb_id
        for condition in sources
        if isinstance(condition.source, TmdbItemSource)
        for tmdb_id in condition.source.tmdb_ids
    ]
    assert named == list(range(1, 1253))
    assert len(criteria.field_conditions()) == len(untagged)
    # The criteria are a valid rule as saved.
    CollectionRuleWrite.model_validate(
        {"libraries": [{"library_id": "1:movies", "criteria": criteria.model_dump()}]}
    )

    too_many = [holding_movie(n, imdb_id=f"tt{n}") for n in range(1, 2002)]
    with pytest.raises(InvalidRequestError, match="more titles without a TMDB ID"):
        member_criteria(row, too_many, franchise=None)
    with pytest.raises(InvalidRequestError, match="no members to keep"):
        member_criteria(row, [], franchise=None)


async def test_orphan_reverses_adoption_keeping_the_server_copy(
    manager: Manager,
) -> None:
    identity = await create(manager)
    await edit(manager, identity, collection_group="Sagas")

    detail = await manager.service.adoption.orphan(identity)

    assert not detail.managed
    assert detail.rule is None
    assert detail.collection_group is None
    assert not detail.withheld
    assert detail.member_ids == manager.ids
    # The group outlives its last collection, until it is deleted.
    assert await manager.service.groups.names() == ["Films", "Sagas"]
    with pytest.raises(ConflictError, match="does not manage"):
        await manager.service.adoption.orphan(identity)
    refused = await run_bulk(manager, "orphan", [identity])
    assert refused.errors == {identity: "Overture does not manage it"}

    adopted = await adopt(manager, identity, "Sagas")
    assert adopted.managed
    orphaned = await run_bulk(manager, "orphan", [identity])
    assert orphaned.collection_ids == [identity]


async def test_orphan_refuses_a_collection_without_a_server_copy(
    manager: Manager,
) -> None:
    identity = await create(manager)
    await manager.service.editor.delete(identity, target="server")

    with pytest.raises(ConflictError, match="not on the media server"):
        await manager.service.adoption.orphan(identity)
    assert (await manager.service.reader.get(identity)).managed


def test_assigning_or_adopting_into_a_group_names_one() -> None:
    for operation in ("set_group", "adopt"):
        with pytest.raises(ValidationError, match="Choose a group"):
            BulkCollectionOperation(collection_ids=[1], operation=operation)
    with pytest.raises(ValidationError, match="at least 1"):
        CollectionAdoptionRequest(group="  ")  # blank, once stripped


async def test_unmanaged_collections_accept_only_adoption(manager: Manager) -> None:
    identity = await create_unmanaged(manager)
    for change in (
        edit(manager, identity, collection_group="Films", title="X"),
        manager.service.rules.sync(identity),
        manager.service.editor.delete(identity),
        manager.service.editor.set_monitored(identity, monitored=False),
        edit(manager, identity, rule=library_rule(titles(11))),
    ):
        with pytest.raises(ConflictError, match="Adopt the collection"):
            await change
    refused = await run_bulk(manager, "set_group", [identity], collection_group="Sagas")
    assert refused.errors == {identity: "Adopt the collection before changing it"}

    await adopt(manager, identity, "Films")
    await manager.service.editor.set_monitored(identity, monitored=False)
    again = await run_bulk(manager, "adopt", [identity], collection_group="Films")
    assert again.errors == {identity: "Overture already manages it"}


async def test_orphaning_leaves_plex_copies_for_the_next_sync_to_list(
    manager: Manager, database: Database
) -> None:
    detail = await created(manager, MOVIE_AND_SHOW, title="Everything")

    orphaned = await manager.service.adoption.orphan(detail.id)

    assert orphaned.managed is False
    assert orphaned.library_ids == ["1:movies"]
    assert manager.provider.deleted == []
    async with database.read_session() as session:
        row = await CollectionRepository(session).get(detail.id)
        assert row is not None
        assert [
            delivery.server_item_id
            for delivery in read_asset(row, ServerAsset.POSTER).deliveries
        ] == ["1"]


async def test_a_smart_collection_without_a_server_copy_cannot_be_adopted(
    manager: Manager, database: Database
) -> None:
    async with database.write_session() as session:
        row = stored_collection(
            title="Plex filter",
            kind=CollectionKind.SMART,
            library_id="1:movies",
        )
        session.add(row)
        await session.flush()
        identity = row_id(row)

    with pytest.raises(ConflictError, match="has no server copy"):
        await manager.service.adoption.adopt(
            identity, CollectionAdoptionRequest(group="Kept")
        )


async def test_an_orphan_shows_what_overtures_choices_gave_its_server(
    manager: Manager,
) -> None:
    manager.provider.choices = {"genre": [("12", "Action")]}
    await save_group(manager, "Films", sort_title_format="{group} {title}")
    made = await created(
        manager,
        library_rule(
            where(FilterField.GENRE, FilterOperator.IS, "Action"),
            smart=True,
            summary_format="All of {title}",
        ),
    )
    async with rewriting(manager, made.id) as row:
        # The server's own match, which Overture's choice stood before.
        row.provider_tmdb_id, row.tmdb_collection_id = 10, 20

    orphan = await manager.service.adoption.orphan(made.id)

    assert (orphan.sort_title, orphan.summary) == ("Films Saga", "All of Saga")
    assert orphan.kind is CollectionKind.SMART
    assert orphan.tmdb_collection_id == 10
