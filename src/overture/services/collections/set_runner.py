"""Collection sets: one generated collection per value of a dimension."""

lazy from collections.abc import Collection, Iterable
lazy from dataclasses import dataclass

lazy from pydantic import ValidationError

lazy from overture.collection_rules.fields import DIMENSIONS
lazy from overture.db.models.collection_group import CollectionGroup
lazy from overture.db.models.media_collection import MediaCollection
lazy from overture.db.stored import stored_id
lazy from overture.domain import JobOutcome, MediaType, SetDimension
lazy from overture.jobs.progress_log import Report
lazy from overture.repositories.collections import CollectionRepository
lazy from overture.schemas.collections import (
    CollectionCreate,
    CollectionGenerator,
    CollectionGeneratorBase,
    CollectionIdentity,
    CollectionLibraryCriteria,
    CollectionPolicyBase,
    CollectionRuleWrite,
    CollectionSetEntry,
    CollectionSetPreview,
)
lazy from overture.services.collections.access import CollectionAccess
lazy from overture.services.collections.criteria import TERM_FIELDS, criteria_terms
lazy from overture.services.collections.editor import CollectionEditor
lazy from overture.services.collections.membership import Membership
lazy from overture.services.collections.rules import rule_read
lazy from overture.services.collections.sets import (
    SetValue,
    alias_names,
    count_values,
    set_values,
)
lazy from overture.services.collections.sources import SourceResolver
lazy from overture.services.collections.validation import CollectionValidator
lazy from overture.utils.failures import EXPECTED_ERRORS, failure_reason
lazy from overture.utils.time import utc_now


@dataclass(slots=True)
class _SetCollection:
    """One value of a set across its libraries: the collection it makes."""

    title: str
    libraries: list[CollectionLibraryCriteria]
    count: int


class CollectionSets:
    """Preview and run a group's set, creating, refreshing and removing its members."""

    def __init__(
        self,
        *,
        access: CollectionAccess,
        validator: CollectionValidator,
        membership: Membership,
        editor: CollectionEditor,
        sources: SourceResolver,
    ) -> None:
        self._access = access
        self._validator = validator
        self._membership = membership
        self._editor = editor
        self._sources = sources

    async def preview(self, body: CollectionSetPreview) -> list[CollectionSetEntry]:
        """Preview a set's collections in each library, saving nothing."""
        async with self._access.database.read_session() as session:
            minimum = (
                body.minimum_items
                or (
                    await self._access.policy(
                        session, await CollectionRepository(session).group(body.group)
                    )
                ).minimum_items
            )
            listed = await CollectionRepository(session).list_listed()
        made = _made_by_set(listed, body.group)
        taken = {
            (library_id, row.title.casefold()): row.id
            for row in listed
            if not row.deselected
            and (row.generated_value is None or row.group_name != body.group)
            for library_id in row.library_ids
        }
        types = await self._access.libraries.library_types(body.generator.library_ids)
        return [
            CollectionSetEntry(
                library_id=library_id,
                value=value.value,
                title=value.title,
                member_count=value.count,
                below_minimum=below,
                collection_id=made[value.value].id if value.value in made else None,
                title_taken_by=None
                if value.value in made
                else taken.get((library_id, value.title.casefold())),
            )
            for library_id, media_type in types.items()
            for value, below in await self._values(
                media_type,
                body.generator,
                library_id,
                group=body.group,
                minimum=minimum,
                made=made,
            )
        ]

    async def run(
        self,
        group: CollectionGroup,
        generator: CollectionGenerator,
        report: Report,
    ) -> set[int]:
        """Create the set's new collections, update the rest and deselect stale ones.

        A value makes one collection across every library that holds it. A
        value no library holds, or the set does not select, is
        deselected: its collection leaves the server when it next syncs, until
        the set selects it again. Returns the deselected collections still on
        a server, which that sync takes off. Values below the minimum are left
        to the minimum policy, applied when each collection syncs. Overture
        keeps every collection until it is deleted explicitly.
        """
        async with self._access.database.read_session() as session:
            policy = await self._access.policy(session, group)
            listed = await CollectionRepository(session).list_listed()
        made = _made_by_set(listed, group.name)
        types = await self._access.libraries.library_types(generator.library_ids)
        selected: dict[str, _SetCollection] = {}
        for library_id, media_type in types.items():
            for value, _ in await self._values(
                media_type,
                generator,
                library_id,
                group=group.name,
                minimum=policy.minimum_items,
                made=made,
            ):
                found = selected.setdefault(
                    value.value, _SetCollection(value.title, [], 0)
                )
                found.libraries.append(
                    CollectionLibraryCriteria(
                        library_id=library_id, criteria=value.criteria
                    )
                )
                found.count += value.count
        await self._deselect(
            [row for value, row in made.items() if value not in selected],
            [row for value, row in made.items() if value in selected],
        )
        for value, collection in selected.items():
            # An existing collection below the minimum is the minimum
            # policy's to withhold or keep when it syncs.
            if collection.count >= policy.minimum_items or value in made:
                try:
                    await self._save_value(
                        group, generator, value, collection, made.get(value)
                    )
                except EXPECTED_ERRORS as exc:
                    reason = failure_reason(exc)
                except ValidationError as exc:
                    reason = "; ".join(error["msg"] for error in exc.errors())
                else:
                    continue
                await report(
                    JobOutcome.ERROR,
                    collection.title,
                    f"its group's set could not save it: {reason}",
                    finished=False,
                )
        async with self._access.database.write_session() as session:
            saved = await session.get(CollectionGroup, group.id)
            if saved is not None:
                saved.generated_at = utc_now()
                session.add(saved)
        await self._access.changed()
        return {
            stored_id(row)
            for value, row in made.items()
            if value not in selected and row.copies
        }

    async def _deselect(
        self, stale: list[MediaCollection], selected: list[MediaCollection]
    ) -> None:
        """Record which of the set's collections its values still select."""
        changed = {
            stored_id(row): deselected
            for rows, deselected in ((stale, True), (selected, False))
            for row in rows
            if row.deselected is not deselected
        }
        if not changed:
            return
        async with self._access.database.write_session() as session:
            repo = CollectionRepository(session)
            for collection_id, deselected in changed.items():
                row = await repo.get(collection_id)
                if row is not None:
                    row.deselected = deselected
                    session.add(row)

    async def _values(
        self,
        media_type: MediaType,
        generator: CollectionGeneratorBase,
        library_id: str,
        *,
        group: str | None,
        minimum: int,
        made: Collection[str],
    ) -> list[tuple[SetValue, bool]]:
        """The set's values in one library, and whether each is below the minimum.

        Franchises that collections outside the group are, and new ones below
        the minimum, are left out rather than looked up on TMDB; a value whose
        collection the set *made* stays, for the minimum policy to decide.
        """
        self._validator.generator(library_id, media_type, generator)
        field = DIMENSIONS[generator.dimension].field
        criteria = [
            generator.criteria,
            *(
                value.criteria[media_type]
                for value in generator.custom_values
                if media_type in value.criteria
            ),
        ]
        items = await self._access.libraries.library_items(
            library_id,
            media_type,
            criteria_terms(
                criteria,
                [TERM_FIELDS[field]]
                if field is not None and field in TERM_FIELDS
                else [],
            ),
        )
        context, _ = await self._membership.context(
            media_type,
            library_id,
            criteria,
            items,
            collection_id=None,
        )
        counts = count_values(generator, media_type, items, context)
        names: dict[str, str] = {}
        if generator.dimension is SetDimension.FRANCHISE:
            elsewhere = await self._franchises_elsewhere(group)
            aliased = alias_names(generator)
            for value, count in list(counts.items()):
                name = None
                if count >= minimum or value in made:
                    # Merged franchises make a collection of its own, as a
                    # universe does, under the name their alias gives it.
                    name = aliased.get(value)
                    if "|" not in value and int(value) in elsewhere:
                        name = None
                    elif name is None:
                        name = await self._sources.franchise_name(int(value))
                if name is None:
                    del counts[value]
                else:
                    names[value] = name
        return [
            (value, value.count < minimum)
            for value in set_values(generator, media_type, counts, names)
        ]

    async def _franchises_elsewhere(self, group: str | None) -> set[int]:
        """TMDB franchises that collections outside the group are.

        A collection merely naming a franchise among others, as a universe
        does, leaves the franchise its own collection.
        """
        async with self._access.database.read_session() as session:
            return {
                row.tmdb_collection_id
                for row in await CollectionRepository(session).list_listed()
                if row.group_name != group and row.tmdb_collection_id is not None
            }

    async def _save_value(
        self,
        group: CollectionGroup,
        generator: CollectionGenerator,
        value: str,
        collection: _SetCollection,
        made: MediaCollection | None,
    ) -> None:
        """Create the value's collection, or bring the one *made* before up to date."""
        rule = CollectionRuleWrite(
            libraries=collection.libraries, smart=generator.smart
        )
        if made is None:
            await self._editor.create(
                CollectionCreate(
                    title=collection.title, collection_group=group.name, rule=rule
                ),
                generated_value=value,
            )
            return
        collection_id = stored_id(made)
        async with self._access.locked(collection_id):
            async with self._access.database.read_session() as session:
                row = await self._access.require_managed(session, collection_id)
            current = rule_read(row)
            if (
                row.title == collection.title
                and current.libraries == rule.libraries
                and current.smart == rule.smart
            ):
                return
            choices = current.model_dump(include=set(CollectionPolicyBase.model_fields))
            relinked = await self._editor.save_locked(
                row,
                CollectionIdentity(
                    title=collection.title, collection_group=row.group_name
                ),
                rule=rule.model_copy(update=choices),
            )
        await self._access.updated(collection_id, titles=relinked)


def _made_by_set(
    rows: Iterable[MediaCollection], group: str | None
) -> dict[str, MediaCollection]:
    """The collections the set of the group named *group* made, by value."""
    return {
        row.generated_value: row
        for row in rows
        if row.generated_value is not None and row.group_name == group
    }
