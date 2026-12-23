"""Separators: the empty collections heading a group on Plex."""

lazy import pytest

lazy from overture.db.models.media_collection import MediaCollection
lazy from overture.db.session import Database
lazy from overture.domain import (
    ArtType,
    CollectionKind,
    MediaType,
)
lazy from overture.media_servers.adapters import (
    ServerCollection,
)
lazy from overture.repositories.collections import CollectionRepository
lazy from overture.utils.errors import (
    ConflictError,
    InvalidRequestError,
    NotFoundError,
)
lazy from tests.helpers.collection_fakes import (
    Manager,
)
lazy from tests.helpers.collection_helpers import (
    copy_id,
)
lazy from tests.helpers.collection_workflows import (
    create,
    created,
    delete_group,
    edit,
    errors,
    group_sync,
    run_bulk,
    save_group,
    save_settings,
    stored,
)


async def test_turning_a_separator_on_groups_the_sort_titles_it_heads(
    manager: Manager,
) -> None:
    groups = manager.service.groups
    # Without a sort title its collections sort by their own names, leaving
    # nothing to head, so the group takes one that starts with its name.
    saved = await save_group(manager, "Sagas", separator=True)
    assert saved.sort_title_format == "{group} {title}"
    # A sort title of the group's own that heads it stays.
    await save_group(manager, "Parts", separator=True, sort_title_format="~{title}")
    assert (await groups.policy("Parts")).sort_title_format == "~{title}"


async def test_a_separator_a_server_refuses_is_made_by_the_next_sync(
    manager: Manager,
) -> None:
    await create(manager)
    await save_group(manager, "Films", separator=True)
    manager.provider.refused_libraries = {"1:movies"}

    refused, _ = await group_sync(manager, "Films")

    assert any("Create failed" in line for line in errors(refused))
    manager.provider.refused_libraries = set()
    made, _ = await group_sync(manager, "Films")
    assert not errors(made)
    assert len(manager.provider.created) == 2


async def test_a_separator_refuses_a_sort_title_chosen_that_it_cannot_head(
    manager: Manager,
) -> None:
    groups = manager.service.groups
    # Chosen in the same save, for Plex's letter bar.
    for template in ("{title}", "{title} ({group})"):
        with pytest.raises(InvalidRequestError, match="turn Separator off"):
            await save_group(
                manager, "Sagas", separator=True, sort_title_format=template
            )
    # Edited beside a separator that is already on.
    await save_group(manager, "Parts", separator=True)
    with pytest.raises(InvalidRequestError, match="turn Separator off"):
        await save_group(manager, "Parts", separator=True, sort_title_format="{title}")
    assert (await groups.policy("Parts")).sort_title_format == "{group} {title}"


async def test_a_separator_goes_once_its_inherited_sort_titles_stop_grouping(
    manager: Manager, database: Database
) -> None:
    identity = await create(manager)
    await edit(manager, identity, collection_group="Sagas")
    await save_settings(manager, collection_sort_title_format="{group} {title}")
    await save_group(manager, "Sagas", separator=True)
    await group_sync(manager, "Sagas")

    def separators(rows: list[MediaCollection]) -> list[MediaCollection]:
        return [row for row in rows if row.kind is CollectionKind.SEPARATOR]

    async with database.read_session() as session:
        assert separators(await CollectionRepository(session).list_listed())

    await save_settings(manager, collection_sort_title_format="")
    await group_sync(manager, "Sagas")
    async with database.read_session() as session:
        assert not separators(await CollectionRepository(session).list_listed())


async def test_a_plex_group_separator_heads_its_collections_while_it_is_on(
    manager: Manager, database: Database
) -> None:
    identity = await create(manager)
    await edit(manager, identity, collection_group="Sagas")
    manager.art.selections.clear()

    await save_group(
        manager, "Sagas", separator=True, sort_title_format="{group} {title}"
    )
    # Saving only writes; the group's next sync adds the separator.
    async with database.read_session() as session:
        assert all(
            row.kind is not CollectionKind.SEPARATOR
            for row in await CollectionRepository(session).list_listed()
        )
    await group_sync(manager, "Sagas")

    # The group keeps it, so it is never listed on its own.
    assert all(
        row.kind is not CollectionKind.SEPARATOR
        for row in await manager.service.reader.listed()
    )
    async with database.read_session() as session:
        [separator] = [
            row
            for row in await CollectionRepository(session).list_listed()
            if row.kind is CollectionKind.SEPARATOR
        ]
    assert (separator.title, separator.group_name) == ("Sagas", "Sagas")
    assert separator.child_count == 0
    assert separator.id is not None
    assert copy_id(separator) is not None
    # Its sort title is the group's with no title, so it sorts first.
    assert manager.provider.sort_titles[copy_id(separator) or ""] == "Sagas"
    # Empty, it has no Plex hub to show or hide.
    assert manager.provider.empty[copy_id(separator) or ""] is True
    assert ArtType.POSTER in manager.art.selections
    with pytest.raises(InvalidRequestError, match="group keeps the separator"):
        await edit(manager, separator.id, collection_group="Films", title="Other")

    await save_group(manager, "Sagas", sort_title_format="{group} {title}")
    await group_sync(manager, "Sagas")
    async with database.read_session() as session:
        assert not [
            row
            for row in await CollectionRepository(session).list_listed()
            if row.kind is CollectionKind.SEPARATOR
        ]


async def test_a_separator_sorts_by_its_groups_sort_title_with_an_empty_title(
    manager: Manager, database: Database
) -> None:
    identity = await create(manager)
    await edit(manager, identity, title="The Saga", collection_group="The Sagas")

    await save_group(
        manager, "The Sagas", separator=True, sort_title_format="{group} {title}"
    )
    await group_sync(manager, "The Sagas")

    async with database.read_session() as session:
        rows = await CollectionRepository(session).list_listed()
    [separator] = [row for row in rows if row.kind is CollectionKind.SEPARATOR]
    [member] = [row for row in rows if row.kind is not CollectionKind.SEPARATOR]
    sort_titles = manager.provider.sort_titles
    assert sort_titles[copy_id(separator) or ""] == "Sagas"
    assert sort_titles[copy_id(member) or ""] == "Sagas Saga"
    assert min(title or "" for title in sort_titles.values()) == "Sagas"
    # A separator belongs to its group, which alone shows it.
    assert separator.group_name == "The Sagas"
    assert separator.id not in {row.id for row in await manager.service.reader.listed()}
    with pytest.raises(NotFoundError, match="Collection not found"):
        await manager.service.reader.get(separator.id or 0)


async def test_deleting_group_with_separator_discards_separator(
    manager: Manager,
) -> None:
    identity = await create(manager)
    await edit(manager, identity, collection_group="Sagas")
    await save_group(
        manager, "Sagas", separator=True, sort_title_format="{group} {title}"
    )
    await group_sync(manager, "Sagas")
    async with manager.database.read_session() as session:
        listed = await CollectionRepository(session).list_listed()
    assert any(row.kind is CollectionKind.SEPARATOR for row in listed)

    # Refused for want of a choice, the delete leaves the group and its separator.
    with pytest.raises(InvalidRequestError, match="Choose what happens"):
        await delete_group(manager, "Sagas")
    async with manager.database.read_session() as session:
        listed = await CollectionRepository(session).list_listed()
    assert any(row.kind is CollectionKind.SEPARATOR for row in listed)

    result = await delete_group(manager, "Sagas", collections="both")
    assert not result.errors
    async with manager.database.read_session() as session:
        assert not await CollectionRepository(session).list_listed()


async def test_a_separator_stays_with_the_group_it_heads(manager: Manager) -> None:
    identity = await create(manager)
    await save_group(
        manager, "Films", separator=True, sort_title_format="{group} {title}"
    )
    await group_sync(manager, "Films")
    async with manager.database.read_session() as session:
        listed = await CollectionRepository(session).list_listed()
    separator = next(row for row in listed if row.kind is CollectionKind.SEPARATOR)

    result = await run_bulk(
        manager,
        "set_group",
        [identity, separator.id or 0],
        collection_group="Elsewhere",
    )

    assert result.collection_ids == [identity]
    with pytest.raises(ConflictError, match="Its group keeps the separator"):
        await manager.service.adoption.orphan(separator.id or 0)
    kept = await stored(manager, separator.id or 0)
    assert kept is not None
    assert (kept.group_name, kept.rule is not None) == ("Films", True)


async def test_separator_apply_raises_title_taken_on_collision(
    manager: Manager,
) -> None:
    await created(manager, title="Sagas", group="Other")
    await created(manager, title="Part 2", group="Sagas")
    with pytest.raises(ConflictError, match="already has a collection titled Sagas"):
        await save_group(
            manager, "Sagas", separator=True, sort_title_format="{group} {title}"
        )
    async with manager.database.read_session() as session:
        group = await CollectionRepository(session).group("Sagas")
    assert group is not None
    assert not group.separator


async def test_renaming_a_separated_group_to_a_taken_title_changes_nothing(
    manager: Manager,
) -> None:
    await created(manager, title="Sagas", group="Other")
    await created(manager, title="Part 2", group="Parts")
    await save_group(
        manager, "Parts", separator=True, sort_title_format="{group} {title}"
    )
    with pytest.raises(ConflictError, match="already has a collection titled Sagas"):
        await manager.service.groups.rename("Parts", "Sagas")
    async with manager.database.read_session() as session:
        repo = CollectionRepository(session)
        assert await repo.group("Parts") is not None
        assert await repo.group("Sagas") is None


async def test_a_group_deleted_before_its_sync_is_named_missing(
    manager: Manager,
) -> None:
    with pytest.raises(NotFoundError, match="group not found"):
        await group_sync(manager, "Nowhere")


async def test_a_separator_a_sync_cannot_title_is_reported(manager: Manager) -> None:
    await create(manager)
    await save_group(manager, "Films", separator=True)
    async with manager.database.write_session() as session:
        for row in await CollectionRepository(session).list_all():
            if row.kind is CollectionKind.SEPARATOR:
                await session.delete(row)
        row = await session.get_one(MediaCollection, 1)
        row.title = "Films"
        session.add(row)

    report, _ = await group_sync(manager, "Films")

    [line] = errors(report)
    assert "Films separator" in line


async def test_a_separators_copy_made_on_the_server_before_is_taken_and_kept(
    manager: Manager,
) -> None:
    await create(manager)
    manager.provider.titled["films"] = ServerCollection(
        "77", "Films", (), media_type=MediaType.MOVIE
    )
    manager.provider.members["77"] = []
    await save_group(manager, "Films", separator=True)

    for _ in range(2):
        report, _ = await group_sync(manager, "Films")
        assert not errors(report)

    assert manager.provider.created == ["Saga"]
