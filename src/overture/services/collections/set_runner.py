"""Collection sets: one generated collection per value of a dimension."""

lazy from collections import Counter
lazy from collections.abc import Collection, Mapping
lazy from dataclasses import dataclass

lazy from overture.db.models.collection_group import CollectionGroup
lazy from overture.db.models.collection_rule import CollectionRule
lazy from overture.db.models.media_collection import MediaCollection
lazy from overture.domain import FilterOperator, JobOutcome, MediaType, SetDimension
lazy from overture.jobs.progress_log import Report
lazy from overture.repositories.collections import CollectionRepository
lazy from overture.schemas.collections import (
    CollectionCreate,
    CollectionGenerator,
    CollectionGeneratorBase,
    CollectionLibraryCriteria,
    CollectionRuleWrite,
    CollectionSetEntry,
    CollectionSetPreview,
    FieldCondition,
    FilterGroup,
)
lazy from overture.services.collections.access import CollectionAccess
lazy from overture.services.collections.criteria import TERM_FIELDS, criteria_terms
lazy from overture.services.collections.display import saved_options
lazy from overture.services.collections.editor import CollectionEditor
lazy from overture.services.collections.membership import Membership
lazy from overture.services.collections.rules import rule_read, title_taken
lazy from overture.services.collections.sets import SetValue, count_values, set_values
lazy from overture.services.collections.sources import SourceResolver
lazy from overture.services.collections.validation import CollectionValidator
lazy from overture.utils.collection_fields import (
    DIMENSIONS,
    FIELDS,
    smart_only_dimension,
)
lazy from overture.utils.errors import InvalidRequestError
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
                        session, await self._access.group(session, body.group)
                    )
                ).minimum_items
            )
            listed = await CollectionRepository(session).list_listed()
        existing = {
            row.generated_value: row.id
            for row in listed
            if body.group
            and row.group_name == body.group
            and row.generated_value is not None
        }
        taken = {
            (library_id, row.title.casefold()): row.id
            for row in listed
            if row.generated_value is None or row.group_name != body.group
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
                collection_id=existing.get(value.value),
                title_taken_by=None
                if value.value in existing
                else taken.get((library_id, value.title.casefold())),
            )
            for library_id, media_type in types.items()
            for value, below in await self._values(
                media_type,
                body.generator,
                library_id,
                group=body.group,
                minimum=minimum,
                existing=set(existing),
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
            rules = {
                row.id: row.rule
                for row in listed
                if row.id is not None and row.rule is not None
            }
        members = {
            row.generated_value: row
            for row in listed
            if row.group_id == group.id and row.generated_value is not None
        }
        titles = {
            (library_id, row.title.casefold())
            for row in listed
            if row.generated_value is None or row.group_id != group.id
            for library_id in row.library_ids
        }
        types = await self._access.libraries.library_types(generator.library_ids)
        selected: dict[str, _SetCollection] = {}
        for library_id, media_type in types.items():
            for value, _ in await self._values(
                media_type,
                generator,
                library_id,
                group=group.name,
                minimum=policy.minimum_items,
                existing=set(members),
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
            [row for value, row in members.items() if value not in selected],
            [row for value, row in members.items() if value in selected],
        )
        for value, collection in selected.items():
            # An existing collection below the minimum is the minimum
            # policy's to withhold or keep when it syncs.
            if collection.count >= policy.minimum_items or value in members:
                await self._apply_value(
                    group,
                    generator,
                    value,
                    collection,
                    members=members,
                    titles=titles,
                    rules=rules,
                    report=report,
                )
        async with self._access.database.write_session() as session:
            saved = await session.get(CollectionGroup, group.id)
            if saved is not None:
                saved.generated_at = utc_now()
                session.add(saved)
        await self._access.changed()
        return {
            row.id or 0
            for value, row in members.items()
            if value not in selected and row.copies
        }

    async def _deselect(
        self, stale: list[MediaCollection], selected: list[MediaCollection]
    ) -> None:
        """Record which of the set's collections its values still select."""
        changed = {
            row.id or 0: deselected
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
        existing: Collection[str],
    ) -> list[tuple[SetValue, bool]]:
        """The set's values in one library, and whether each is below the minimum.

        Franchises that collections outside the group are, and new ones below
        the minimum, are left out rather than looked up on TMDB; a franchise
        with a collection in *existing* stays, for the minimum policy to
        decide. Values only Plex knows are counted by Plex.
        """
        self._validator.generator(library_id, media_type, generator)
        server = self._access.servers.server_type(library_id)
        if smart_only_dimension(generator.dimension, server, media_type):
            counts = await self._plex_counts(media_type, generator, library_id)
        else:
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
            for value, count in list(counts.items()):
                name = (
                    await self._sources.franchise_name(int(value))
                    if (count >= minimum or value in existing)
                    and int(value) not in elsewhere
                    else None
                )
                if name is None:
                    del counts[value]
                else:
                    names[value] = name
        return [
            (value, value.count < minimum)
            for value in set_values(generator, media_type, counts, names)
        ]

    async def _plex_counts(
        self, media_type: MediaType, generator: CollectionGeneratorBase, library_id: str
    ) -> Counter[str]:
        """Count each value of a field only Plex knows, as Plex evaluates it."""
        field = DIMENSIONS[generator.dimension].field
        plex = FIELDS[field].plex if field is not None else None
        if field is None or plex is None:
            raise InvalidRequestError("Plex cannot count this dimension")
        smart = self._access.servers.smart(library_id)
        titles = sorted(
            {
                plex.value_of(key, title)
                for key, title in await self._access.libraries.filter_choices(
                    library_id, media_type, plex.key_for(media_type)
                )
            },
            key=str.casefold,
        )
        items = await self._access.libraries.library_items(
            library_id, media_type, criteria_terms([generator.criteria], [])
        )
        counts: Counter[str] = Counter()
        for title in titles:
            criteria = FilterGroup(
                conditions=[
                    FieldCondition(field=field, operator=FilterOperator.IS, value=title)
                ],
                groups=[] if generator.criteria.is_empty() else [generator.criteria],
            )
            total, _ = await smart.find_matching(
                library_id,
                media_type,
                await self._membership.plex_filter(
                    library_id, media_type, criteria, items
                ),
                0,
            )
            counts[title] = total
        return counts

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

    async def _apply_value(
        self,
        group: CollectionGroup,
        generator: CollectionGenerator,
        value: str,
        collection: _SetCollection,
        *,
        members: Mapping[str, MediaCollection],
        titles: set[tuple[str, str]],
        rules: Mapping[int, CollectionRule],
        report: Report,
    ) -> None:
        """Create the value's collection, or bring the existing one up to date."""
        rule = CollectionRuleWrite(
            libraries=collection.libraries, smart=generator.smart
        )
        title = collection.title.casefold()
        library_ids = [entry.library_id for entry in collection.libraries]
        row = members.get(value)
        try:
            if row is not None:
                await self._refresh(row, rules.get(row.id or 0), collection, rule)
                return
            if not any((library_id, title) in titles for library_id in library_ids):
                await self._editor.create(
                    CollectionCreate(
                        title=collection.title, collection_group=group.name, rule=rule
                    ),
                    generated_value=value,
                )
                titles.update((library_id, title) for library_id in library_ids)
                return
            reason = title_taken(collection.title)
        except EXPECTED_ERRORS as exc:
            reason = failure_reason(exc)
        await report(
            JobOutcome.ERROR,
            collection.title,
            f"its group's set could not save it: {reason}",
            finished=False,
        )

    async def _refresh(
        self,
        row: MediaCollection,
        saved: CollectionRule | None,
        collection: _SetCollection,
        rule: CollectionRuleWrite,
    ) -> None:
        """Bring a set's collection in line with the set's current definition."""
        async with self._access.locked(row.id or 0):
            if row.title != collection.title:
                await self._editor.update_locked(
                    row,
                    saved_options(row, saved).model_copy(
                        update={"title": collection.title}
                    ),
                    push=False,
                )
            current = rule_read(saved, row)
            if (
                current is None
                or current.libraries != rule.libraries
                or current.smart != rule.smart
            ):
                overrides = (
                    current.model_dump(exclude={"libraries", "smart", "limit"})
                    if current
                    else {}
                )
                overrides.pop("last_synced_at", None)
                overrides.pop("last_error", None)
                await self._editor.save_rule_locked(
                    row, rule.model_copy(update=overrides)
                )
