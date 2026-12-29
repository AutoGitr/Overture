"""Creating collections and sets: typed in, or filled in from a preset or file."""

lazy import asyncio
lazy from collections.abc import Sequence

lazy from sqlmodel import col, delete

lazy from overture.collection_rules.fields import DIMENSIONS
lazy from overture.db.models.media_collection import MediaCollection
lazy from overture.db.models.preset_use import PresetUse
lazy from overture.db.stored import stored_id
lazy from overture.domain import ArtType
lazy from overture.schemas.art import SaveCollectionArtRequest
lazy from overture.schemas.collection_additions import (
    AddedCollection,
    AddedCollections,
    NewCollection,
    NewSet,
)
lazy from overture.schemas.collection_presets import PresetArt
lazy from overture.schemas.collections import (
    CollectionContentPolicy,
    CollectionGroupPolicy,
    CollectionIdentity,
    CollectionWrite,
)
lazy from overture.services.art.collection_art import CollectionArtService
lazy from overture.services.collection_policy.locks import COLLECTIONS_LOCK
lazy from overture.services.collections.access import CollectionAccess
lazy from overture.services.collections.editor import (
    CollectionEditor,
)
lazy from overture.services.collections.groups import CollectionGroups, filled
lazy from overture.services.collections.preset_uses import collection_use, set_use
lazy from overture.services.collections.rules import group_name
lazy from overture.utils.errors import ConflictError
lazy from overture.utils.failures import Failure, attempt


class CollectionCreator:
    """Create collections and sets, each saved whole or not at all.

    What belongs to one is stored in one transaction: its group's defaults,
    itself, and the preset it came from. Its art is fetched once it is saved.
    """

    def __init__(
        self,
        *,
        access: CollectionAccess,
        editor: CollectionEditor,
        groups: CollectionGroups,
        art: CollectionArtService,
    ) -> None:
        self._access = access
        self._editor = editor
        self._groups = groups
        self._art = art

    async def add(self, items: Sequence[NewCollection | NewSet]) -> AddedCollections:
        """Create each of *items*, in order; one refused leaves the others be."""
        added = [await self._add(item) for item in items]
        self._access.changed()
        await asyncio.gather(
            *(
                self._start_art(outcome, item.source.art)
                for item, outcome in zip(items, added, strict=True)
                if isinstance(item, NewCollection) and item.source and item.source.art
            )
        )
        return AddedCollections(items=added)

    async def _add(self, item: NewCollection | NewSet) -> AddedCollection:
        if isinstance(item, NewSet):
            outcome = AddedCollection(name=item.group, group=item.group)
            saved = await attempt(
                f"Creating the set {item.group}", self._create_set(item)
            )
        else:
            outcome = AddedCollection(name=item.title, group=item.collection_group)
            saved = await attempt(
                f"Creating {item.title}", self._create_collection(item)
            )
        if isinstance(saved, Failure):
            outcome.error = saved.reason
        else:
            outcome.collection_id = saved
        return outcome

    async def _create_collection(self, item: NewCollection) -> int:
        """Save a collection, with the defaults its group takes from its source."""
        body = CollectionWrite(
            **item.model_dump(include=set(CollectionIdentity.model_fields)),
            rule=item.rule,
        )
        row = MediaCollection(title=item.title)
        group = None
        async with self._access.asset_locks.acquire(COLLECTIONS_LOCK):
            defaults = await self._defaults(item)
            save = await self._editor.check_locked(row, body, group=defaults)
            async with self._access.database.write_session() as session:
                if defaults is not None:
                    group = await self._groups.store(session, save.group, defaults)
                await self._editor.store(session, save)
                if item.source and item.preset_id:
                    session.add(
                        collection_use(stored_id(row), item.preset_id, item.source)
                    )
        if group is not None:
            await self._groups.settle(group)
        return stored_id(row)

    async def _defaults(self, item: NewCollection) -> CollectionGroupPolicy | None:
        """What to save the collection's group with, when that changes it.

        Joining the group its source came with gives the group the source's
        defaults where it leaves them at Default; what is set there stays.
        """
        name, source = item.collection_group, item.source_group
        if not name or not source or name.casefold() != source.name.casefold():
            return None
        held = await self._groups.policy(name)
        policy = filled(
            held,
            CollectionGroupPolicy(
                **source.model_dump(include=set(CollectionContentPolicy.model_fields))
            ),
        )
        if policy == held:
            return None
        return await self._groups.check_locked(
            name, policy, (library.library_id for library in item.rule.libraries)
        )

    async def _create_set(self, item: NewSet) -> None:
        """Make a group a set, keeping the defaults the group has and *item* leaves.

        Raises:
            ConflictError: When the group already is a set.
        """
        name = group_name(item.group)
        async with self._access.asset_locks.acquire(COLLECTIONS_LOCK):
            held = await self._groups.policy(name)
            if held.generator is not None:
                raise ConflictError(
                    f'"{name}" already splits by '
                    f"{DIMENSIONS[held.generator.dimension].label}; "
                    "edit that set in the group's settings, or name another group",
                )
            policy = await self._groups.check_locked(name, filled(item.policy, held))
            async with self._access.database.write_session() as session:
                group = await self._groups.store(session, name, policy)
                # An earlier set's preset has nothing to do with this one.
                await session.exec(
                    delete(PresetUse).where(col(PresetUse.group_id) == group.id)
                )
                if item.source and item.preset_id:
                    session.add(set_use(stored_id(group), item.preset_id, item.source))
        await self._groups.settle(group)

    async def _start_art(self, added: AddedCollection, art: PresetArt) -> None:
        """Choose the art a collection starts with, noting what kept it from any."""
        if (collection_id := added.collection_id) is None:
            return
        choices: list[tuple[ArtType, SaveCollectionArtRequest]] = []
        if poster := art.poster:
            body = SaveCollectionArtRequest(url=poster.url, poster_style=poster.style)
            choices.append((ArtType.POSTER, body))
        if background := art.background:
            body = SaveCollectionArtRequest(url=background.url)
            choices.append((ArtType.BACKGROUND, body))
        failed: list[str] = []
        for art_type, body in choices:
            outcome = await attempt(
                f"Choosing the {art_type.value} of {added.name}",
                self._art.save(collection_id, art_type, body),
            )
            if isinstance(outcome, Failure):
                failed.append(f"{art_type.value}: {outcome.reason}")
        added.art_error = "; ".join(failed) or None
