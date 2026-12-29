"""One operation over many collections."""

lazy import pytest
lazy from pydantic import ValidationError

lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.session import Database
lazy from overture.domain import (
    CollectionMode,
    CollectionOrder,
)
lazy from overture.schemas.collections import (
    BulkCollectionOperation,
)
lazy from tests.helpers.collection_fakes import (
    Manager,
)
lazy from tests.helpers.collection_helpers import (
    library_rule,
    titles,
)
lazy from tests.helpers.collection_workflows import (
    chosen,
    create,
    created,
    run_bulk,
    save_group,
    stored,
    synced,
)


async def test_bulk_operations_commit_successes_and_report_invalid_targets(
    manager: Manager, database: Database
) -> None:
    identity = await create(manager)
    result = await run_bulk(
        manager, "set_group", [999, identity], collection_group=" Weekend "
    )
    assert result.collection_ids == [identity]
    assert set(result.errors) == {999}
    detail = await manager.service.reader.get(identity)
    assert detail.collection_group == "Weekend"
    result = await run_bulk(
        manager,
        "apply_sort_title_format",
        [identity],
        sort_title_format="+{group}: {title}",
    )
    assert result.collection_ids == [identity]
    assert (await manager.service.reader.get(identity)).unsynced
    await synced(manager, identity)
    assert manager.provider.sort_titles["1"] == "+Weekend: Saga"
    result = await run_bulk(manager, "set_monitored", [identity], monitored=False)
    assert result.collection_ids == [identity]
    assert not (await manager.service.reader.get(identity)).monitored
    result = await run_bulk(manager, "delete", [identity])
    assert result.collection_ids == [identity]
    assert manager.provider.deleted == ["1"]
    async with database.read_session() as session:
        assert await session.get(MediaItem, manager.ids[0]) is not None


async def test_bulk_operations_order_and_visibility(manager: Manager) -> None:
    col = await created(manager, title="Bulk Config")
    # set_order
    res_order = await run_bulk(
        manager, "set_order", [col.id], order_type=CollectionOrder.RELEASE_ASC
    )
    assert res_order.collection_ids == [col.id]

    # set_visibility
    res_vis = await run_bulk(
        manager,
        "set_visibility",
        [col.id],
        collection_mode=CollectionMode.HIDE,
        visible_home=True,
        visible_shared=True,
        visible_library=True,
    )
    assert res_vis.collection_ids == [col.id]
    refreshed = await manager.service.reader.get(col.id)
    assert refreshed.order_type is CollectionOrder.RELEASE_ASC
    shown = await stored(manager, col.id)
    assert shown.collection_mode is CollectionMode.HIDE
    assert (shown.visible_home, shown.visible_shared, shown.visible_library) == (
        True,
        True,
        True,
    )


async def test_bulk_set_order_without_an_order_inherits_the_groups(
    manager: Manager,
) -> None:
    await save_group(manager, "Sorted", order_type=CollectionOrder.TITLE_ASC)
    col = await created(
        manager,
        chosen(
            manager,
            order_type=CollectionOrder.RELEASE_ASC,
        ),
        title="Own order",
        group="Sorted",
    )
    assert (await manager.service.reader.get(col.id)).order_type is (
        CollectionOrder.RELEASE_ASC
    )

    result = await run_bulk(manager, "set_order", [col.id], order_type=None)

    assert result.errors == {}
    assert result.collection_ids == [col.id]
    assert (await manager.service.reader.get(col.id)).order_type is (
        CollectionOrder.TITLE_ASC
    )


def test_bulk_set_order_requires_a_choice() -> None:
    with pytest.raises(ValidationError, match="Choose a sort"):
        BulkCollectionOperation(operation="set_order", collection_ids=[1])


async def test_bulk_display_edits_keep_inheritance_and_store_reusable_templates(
    manager: Manager,
) -> None:
    detail = await created(
        manager,
        library_rule(
            titles(11),
            summary_format="{title} of {group}",
            active_start_mmdd="01-01",
            active_end_mmdd="12-31",
        ),
        title="First",
    )
    for operation in (
        BulkCollectionOperation(
            operation="set_visibility",
            collection_ids=[detail.id],
            visible_shared=True,
        ),
        BulkCollectionOperation(
            operation="apply_sort_title_format",
            collection_ids=[detail.id],
            sort_title_format="01_{title}",
        ),
    ):
        result = await manager.service.bulk.run(operation)
        assert not result.errors
    refreshed = await manager.service.reader.get(detail.id)
    assert refreshed.summary == "First of Films"
    assert refreshed.sort_title == "01_First"
    assert refreshed.rule is not None
    assert refreshed.rule.summary_format == "{title} of {group}"
    assert refreshed.rule.sort_title_format == "01_{title}"
    assert refreshed.rule.active_start_mmdd == "01-01"
    assert refreshed.rule.visible_home is None
    assert refreshed.rule.visible_shared is True
    assert refreshed.rule.order_type is None


async def test_bulk_delete_removes_only_the_server_copy_when_asked(
    manager: Manager,
) -> None:
    identity = await create(manager)

    result = await run_bulk(manager, "delete", [identity], delete_target="server")

    assert result.collection_ids == [identity]
    detail = await manager.service.reader.get(identity)
    assert detail.withheld
    assert detail.managed
