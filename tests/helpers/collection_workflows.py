"""Work collections through a service, as a person or a run does."""

lazy import asyncio
lazy from collections.abc import AsyncGenerator, Coroutine, Mapping, Sequence
lazy from contextlib import asynccontextmanager
lazy from typing import Any

lazy from overture.config import Settings
lazy from overture.db.models.library import Library
lazy from overture.db.models.media_collection import MediaCollection
lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.models.media_item_copy import MediaItemCopy
lazy from overture.db.models.media_server import MediaServer
lazy from overture.domain import (
    CollectionKind,
    FilterField,
    FilterOperator,
    MediaType,
    SetDimension,
    SyncMode,
    TermKind,
    TmdbChart,
)
lazy from overture.repositories.collection_items import (
    CollectionItemRepository,
    TermSelection,
)
lazy from overture.repositories.collections import CollectionRepository
lazy from overture.schemas.collection_additions import (
    AddedCollection,
    NewCollection,
    NewSet,
)
lazy from overture.schemas.collections import (
    BulkCollectionOperation,
    BulkCollectionOperationResult,
    CollectionAdoptionRequest,
    CollectionDetail,
    CollectionGenerator,
    CollectionGroupDelete,
    CollectionGroupPolicy,
    CollectionLibraryPreview,
    CollectionPreviewRequest,
    CollectionRuleWrite,
    CollectionSetEntry,
    CollectionSetPreview,
    CollectionWrite,
)
lazy from overture.schemas.criteria import FilterGroup, TmdbChartSource
lazy from overture.services.collections.display import saved_identity
lazy from overture.utils.time import utc_now
lazy from tests.helpers.collection_fakes import (
    JellyfinProvider,
    Manager,
    TwoServers,
    beside,
    settings_row,
    where,
)
lazy from tests.helpers.collection_helpers import (
    server_copy,
    sources,
    spanning_rule,
    titles,
)
lazy from tests.helpers.sync_helpers import RecordedReport
lazy from tests.helpers.waits import HANG_GUARD

#: A rule holding the first fixture movie and the fixture show.
MOVIE_AND_SHOW = spanning_rule(
    {
        "1:movies": titles(11),
        "1:shows": where(FilterField.TITLE, FilterOperator.IS, "Anime Series"),
    }
)

#: Criteria naming TMDB's popular titles, of which the library lacks one.
POPULAR = sources(TmdbChartSource(chart=TmdbChart.POPULAR, limit=3))


def chosen(
    manager: Manager, ids: list[int] | None = None, **fields: object
) -> CollectionRuleWrite:
    """A rule naming exactly these fixture movies, by their TMDB IDs, in Append."""
    picked = manager.ids if ids is None else ids
    return spanning_rule(
        {"1:movies": titles(*(11 + manager.ids.index(item) for item in picked))},
        sync_mode=SyncMode.APPEND,
        **fields,
    )


async def save(
    manager: Manager,
    rule: CollectionRuleWrite | None = None,
    *,
    title: str = "Saga",
    group: str = "Films",
    tmdb_collection_id: int | None = None,
) -> CollectionDetail:
    """Save a new collection in Overture, of every fixture movie without a *rule*."""
    added = await add(
        manager,
        NewCollection(
            kind="collection",
            title=title,
            collection_group=group,
            tmdb_collection_id=tmdb_collection_id,
            rule=rule or chosen(manager),
        ),
    )
    return await manager.service.reader.get(added.collection_id or 0)


class RefusedError(Exception):
    """Why a collection or set was not created."""


async def add(manager: Manager, item: NewCollection | NewSet) -> AddedCollection:
    """Create a collection or set.

    Raises:
        RefusedError: When it was refused.
    """
    [added] = (await manager.service.creator.add([item])).items
    if added.error is not None:
        raise RefusedError(added.error)
    return added


async def created(
    manager: Manager,
    rule: CollectionRuleWrite | None = None,
    *,
    title: str = "Saga",
    group: str = "Films",
    tmdb_collection_id: int | None = None,
) -> CollectionDetail:
    """Save a collection as :func:`save` does, then sync it."""
    detail = await save(
        manager, rule, title=title, group=group, tmdb_collection_id=tmdb_collection_id
    )
    return await synced(manager, detail.id)


async def create(manager: Manager, ids: list[int] | None = None) -> int:
    """Create and sync Saga, holding these fixture movies; return its ID."""
    return (await created(manager, chosen(manager, ids))).id


async def create_unmanaged(manager: Manager) -> int:
    """Saga as a server sync imports it: listed, with no rule."""
    identity = await create(manager)
    await unmanage(manager, identity)
    return identity


async def unmanage(manager: Manager, collection_id: int) -> None:
    """Leave a collection as one a server sync listed, without its rule."""
    async with manager.database.write_session() as session:
        await session.delete(await CollectionRepository(session).rule(collection_id))


async def synced(manager: Manager, collection_id: int) -> CollectionDetail:
    """Sync a saved collection and read it back."""
    await manager.service.rules.sync(collection_id)
    return await manager.service.reader.get(collection_id)


async def edit(
    manager: Manager, collection_id: int, **changes: object
) -> CollectionDetail:
    """Save a collection's page with *changes*, keeping what else names it."""
    identity = saved_identity(await stored(manager, collection_id))
    return await manager.service.editor.update(
        collection_id,
        CollectionWrite.model_validate(
            {
                "title": identity.title,
                "collection_group": identity.collection_group,
                **changes,
            }
        ),
    )


async def choose(
    manager: Manager,
    collection_id: int,
    *,
    title: str | None = None,
    collection_group: str | None = None,
    **choices: object,
) -> CollectionDetail:
    """Save a collection's page with these *choices* changed in its rule."""
    rule = (await manager.service.reader.get(collection_id)).rule
    assert rule is not None
    names = {"title": title, "collection_group": collection_group}
    return await edit(
        manager,
        collection_id,
        rule=rule.model_dump(include=set(CollectionRuleWrite.model_fields)) | choices,
        **{name: value for name, value in names.items() if value is not None},
    )


async def save_group(
    manager: Manager, name: str, **policy: object
) -> CollectionGroupPolicy:
    """Save a group with these choices, inheriting every other."""
    return await manager.service.groups.save_policy(
        name, CollectionGroupPolicy.model_validate(policy)
    )


async def add_set(manager: Manager, name: str, **policy: object) -> None:
    """Create a set in the group *name* with these choices."""
    await add(
        manager,
        NewSet(
            kind="set", group=name, policy=CollectionGroupPolicy.model_validate(policy)
        ),
    )


async def delete_group(
    manager: Manager, name: str, **choice: object
) -> BulkCollectionOperationResult:
    """Delete a group, doing with its collections what *choice* says."""
    return await manager.service.groups.delete(
        name, CollectionGroupDelete.model_validate(choice)
    )


async def adopt(manager: Manager, collection_id: int, group: str) -> CollectionDetail:
    """Adopt an unmanaged collection into *group*."""
    return await manager.service.adoption.adopt(
        collection_id, CollectionAdoptionRequest(group=group)
    )


async def preview_rule(
    manager: Manager, rule: CollectionRuleWrite, collection_id: int | None = None
) -> list[CollectionLibraryPreview]:
    """What *rule* selects in each of its libraries."""
    found = await manager.service.discovery.preview(
        CollectionPreviewRequest(rule=rule, collection_id=collection_id)
    )
    return found.libraries


def movie_set(dimension: SetDimension, **fields: object) -> CollectionGenerator:
    """A set splitting the fixture movies by *dimension*."""
    return CollectionGenerator.model_validate(
        {"dimension": dimension, "library_ids": ["1:movies"], **fields}
    )


#: A set of the fixture movies' two decades.
DECADES = movie_set(SetDimension.DECADE, title_format="{value}s")


async def preview_set(
    manager: Manager, generator: CollectionGenerator, **fields: object
) -> list[CollectionSetEntry]:
    """The collections a set would make, saving nothing."""
    return await manager.service.sets.preview(
        CollectionSetPreview.model_validate({"generator": generator, **fields})
    )


async def group_sync(manager: Manager, name: str) -> tuple[RecordedReport, list[int]]:
    """Sync a group as a run does; return its log and the group's collections."""
    report = RecordedReport()
    await manager.service.groups.sync(name, report)
    return report, sorted(
        row.id
        for row in await manager.service.reader.listed()
        if row.collection_group == name
    )


def errors(report: RecordedReport) -> list[str]:
    """The lines of a run's log that report a failure."""
    return [line for line in report.lines if " Error " in f" {line} "]


async def run_bulk(
    manager: Manager, operation: str, collection_ids: list[int], **fields: object
) -> BulkCollectionOperationResult:
    """Run one operation over these collections."""
    return await manager.service.bulk.run(
        BulkCollectionOperation.model_validate(
            {"operation": operation, "collection_ids": collection_ids, **fields}
        )
    )


async def waits_for(
    manager: Manager, lock: int | str, change: Coroutine[Any, Any, object]
) -> None:
    """Check that *change* does not finish while *lock* is held, and then does."""
    async with manager.asset_locks.acquire(lock):
        changing = asyncio.create_task(change)
        done, _ = await asyncio.wait({changing}, timeout=0.2)
        assert not done, [task.exception() or task.result() for task in done]
    async with asyncio.timeout(HANG_GUARD):
        await changing


async def save_settings(manager: Manager, **values: object) -> None:
    """Save the app's settings with these *values*."""
    async with manager.database.write_session() as session:
        await session.merge(settings_row(**values))


async def stored(manager: Manager, collection_id: int) -> MediaCollection:
    """A collection as the database holds it."""
    async with manager.database.read_session() as session:
        return await session.get_one(MediaCollection, collection_id)


@asynccontextmanager
async def rewriting(
    manager: Manager, collection_id: int
) -> AsyncGenerator[MediaCollection]:
    """Change a stored collection behind the service's back."""
    async with manager.database.write_session() as session:
        yield await session.get_one(MediaCollection, collection_id)


async def record_second_server(manager: Manager) -> None:
    """Record another server and its library ``2:movies``, beside the fixture's."""
    async with manager.database.write_session() as session:
        session.add(MediaServer(id=2, key="second", title="Second", identity="second"))
        await session.flush()
        session.add(
            Library(
                id="2:movies", media_type=MediaType.MOVIE, server_id=2, title="Movies"
            )
        )


async def span_second_server(manager: Manager, collection_id: int) -> None:
    """Record a server that left ``MEDIA_SERVERS`` and the collection's copy there."""
    await record_second_server(manager)
    async with manager.database.write_session() as session:
        row = await session.get_one(MediaCollection, collection_id)
        row.copies.append(
            server_copy(
                "2:movies",
                "away",
                criteria=FilterGroup.model_validate(row.libraries[0].criteria),
            )
        )
        session.add(row)
        library = await session.get_one(Library, ("2:movies", MediaType.MOVIE))
        library.removed_at = utc_now()
        session.add(library)


async def with_jellyfin(manager: Manager, app_config: Settings) -> Manager:
    """The fixture's collections on its Plex server and a Jellyfin one beside it.

    The Jellyfin server is the returned manager's provider, and holds the
    first movie, as ``j0``, in the library ``2:movies``.
    """
    await record_second_server(manager)
    await hold_on_jellyfin(manager, 0)
    jellyfin = JellyfinProvider(app_config)
    return beside(
        manager,
        app_config,
        jellyfin,
        TwoServers(app_config, manager.provider, jellyfin),
    )


async def hold_on_jellyfin(manager: Manager, *movies: int) -> None:
    """Have the Jellyfin server beside hold these fixture movies too, as ``j<n>``."""
    async with manager.database.write_session() as session:
        session.add_all(
            MediaItemCopy(
                media_item_id=manager.ids[number],
                server_id=2,
                server_item_id=f"j{number}",
                library_id="2:movies",
                media_type=MediaType.MOVIE,
            )
            for number in movies
        )


async def separators(manager: Manager) -> list[MediaCollection]:
    """The separators the database holds, which no list of collections shows."""
    async with manager.database.read_session() as session:
        return [
            row
            for row in await CollectionRepository(session).list_all()
            if row.kind is CollectionKind.SEPARATOR
        ]


async def members(manager: Manager, detail: CollectionDetail) -> list[MediaItem]:
    """The items a collection holds, in its display order."""
    async with manager.database.read_session() as session:
        return [
            await session.get_one(MediaItem, identity) for identity in detail.member_ids
        ]


async def stored_labels(manager: Manager) -> dict[str, Sequence[str]]:
    """The labels Overture holds for each fixture movie, by the server's ID."""
    async with manager.database.read_session() as session:
        return {
            item.server_item_id: item.values(TermKind.LABEL)
            for item in await CollectionItemRepository(session).library_items(
                MediaType.MOVIE, "1:movies", TermSelection(frozenset({TermKind.LABEL}))
            )
        }


async def server_copies(
    manager: Manager, collection_id: int
) -> Mapping[str, str | None]:
    """The server's ID of the copy holding each of a collection's libraries."""
    return {
        library_id: copy.server_item_id
        for copy in (await stored(manager, collection_id)).copies
        for library_id in copy.library_ids
    }
