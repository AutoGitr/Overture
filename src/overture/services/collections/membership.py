"""Which items criteria select, and the labels and queries Plex evaluates them by."""

lazy from collections.abc import Iterable, Mapping, Sequence
lazy from itertools import batched

lazy from overture.collection_rules.fields import labelled_field
lazy from overture.db.models.media_collection import CollectionLibrary
lazy from overture.db.session import CHUNK_SIZE
lazy from overture.domain import (
    CollectionOrder,
    FilterField,
    FilterOperator,
    MediaType,
    ServerType,
    TermKind,
    library_server,
)
lazy from overture.media_servers.plex.query import (
    choice_keys,
    compile_plex_query,
    plex_field,
    tag_keys,
)
lazy from overture.repositories.collection_items import (
    CollectionItem,
    CollectionItemRepository,
    TermSelection,
)
lazy from overture.repositories.collections import CollectionRepository
lazy from overture.repositories.copies import CopyRepository
lazy from overture.repositories.terms import TermRepository
lazy from overture.schemas.criteria import FilterGroup
lazy from overture.services.collections.access import CollectionAccess, LibraryScope
lazy from overture.services.collections.criteria import (
    CriteriaContext,
    FieldValue,
    evaluate,
    field_value,
    order_items,
)
lazy from overture.services.collections.rules import criteria_of
lazy from overture.services.collections.sources import (
    SOURCE_LABEL_PREFIX,
    SourceResolver,
    condition_label,
    source_label,
)
lazy from overture.utils.errors import InvalidRequestError
lazy from overture.utils.failures import attempt
lazy from overture.utils.time import local_now


def resolve_members(
    ids: list[int], items: list[CollectionItem]
) -> list[CollectionItem]:
    """Return the items *ids* name, in their order.

    Raises:
        InvalidRequestError: An ID repeats or names no item of *items*.
    """
    by_id = {item.id: item for item in items}
    if len(set(ids)) != len(ids) or any(item_id not in by_id for item_id in ids):
        raise InvalidRequestError(
            "Members must be distinct active server items in the selected library",
        )
    return [by_id[item_id] for item_id in ids]


def display_order(
    items: list[CollectionItem], order: CollectionOrder
) -> list[CollectionItem]:
    """Show members as the server orders them; stored order is the custom one."""
    if order in {CollectionOrder.CUSTOM, CollectionOrder.RANDOM}:
        return items
    return order_items(items, order)


#: Every label of a library's items.
_LABELS = TermSelection(frozenset({TermKind.LABEL}))

#: The fields that test which other collections hold a title.
_COLLECTION_FIELDS = frozenset({FilterField.COLLECTION, FilterField.IN_COLLECTION})


class Membership:
    """Resolve criteria into members, locally or as a Plex smart filter."""

    def __init__(self, *, access: CollectionAccess, sources: SourceResolver) -> None:
        self._access = access
        self._sources = sources

    async def context(
        self,
        media_type: MediaType,
        library_id: str,
        criteria: Sequence[FilterGroup],
        items: list[CollectionItem],
        *,
        collection_id: int | None,
    ) -> tuple[CriteriaContext, dict[str, list[int]]]:
        """Resolve each source once, and the other collections the criteria test.

        *collection_id* is the collection the criteria select for, if saved.
        """
        conditions = [
            found for group in criteria for found in group.source_conditions()
        ]
        region = await self._access.libraries.region() if conditions else ""
        resolved: dict[str, list[int]] = {}
        for condition in conditions:
            if condition.key not in resolved:
                resolved[condition.key] = await self._sources.resolve(
                    condition.source, media_type, items, region=region
                )
        collections = (
            await self._access.libraries.memberships(library_id, collection_id)
            if any(
                condition.field in _COLLECTION_FIELDS
                for group in criteria
                for condition in group.field_conditions()
            )
            else {}
        )
        context = CriteriaContext(
            sources={key: frozenset(ids) for key, ids in resolved.items()},
            collections=collections,
            now=local_now(self._access.app_config.tzinfo),
        )
        return context, resolved

    async def wanted(
        self,
        media_type: MediaType,
        library_id: str,
        criteria: FilterGroup,
        items: list[CollectionItem],
        *,
        order: CollectionOrder,
        limit: int | None,
        collection_id: int | None,
    ) -> list[CollectionItem]:
        """The members criteria select, ordered, up to the limit.

        A custom order follows the first source the criteria include.
        """
        context, resolved = await self.context(
            media_type, library_id, [criteria], items, collection_id=collection_id
        )
        source_order = next(
            (
                resolved[condition.key]
                for condition in criteria.source_conditions()
                if condition.operator is FilterOperator.IS
            ),
            list[int](),
        )
        return order_items(
            evaluate(items, criteria, context),
            order,
            source_order=source_order,
            limit=limit,
        )

    async def wanted_in(
        self,
        scopes: Sequence[LibraryScope],
        *,
        order: CollectionOrder,
        limit: int | None,
    ) -> dict[str, list[CollectionItem]]:
        """The members each library's criteria select, by library."""
        return {
            scope.library_id: await self.wanted(
                scope.media_type,
                scope.library_id,
                scope.criteria,
                scope.items,
                order=order,
                limit=limit,
                collection_id=scope.collection_id,
            )
            for scope in scopes
        }

    async def sync_labels(
        self,
        library_id: str,
        media_type: MediaType,
        wanted: Mapping[str, set[int]],
    ) -> None:
        """Put each label on exactly its *wanted* items of a library, on Plex and here.

        Plex replaces an item's labels with those it is sent, so each label
        goes beside what the item holds by then, the labels before it included.
        """
        async with self._access.database.read_session() as session:
            items = await CollectionItemRepository(session).library_items(
                media_type, library_id, _LABELS
            )
        server_ids = {item.id: item.server_item_id for item in items}
        held = {item.id: list(item.values(TermKind.LABEL)) for item in items}
        for label, ids in wanted.items():
            folded = label.casefold()
            labeled = {
                item_id
                for item_id, labels in held.items()
                if folded in map(str.casefold, labels)
            }
            add, remove = (held.keys() & ids) - labeled, labeled - ids
            if not add and not remove:
                continue
            await self._access.servers.smart(library_id).sync_labels(
                library_id,
                media_type,
                label,
                add={server_ids[item_id]: held[item_id] for item_id in add},
                remove_ids=sorted(server_ids[item_id] for item_id in remove),
            )
            await self._store_label(library_id, label, add=add, remove=remove)
            for item_id in add | remove:
                others = [
                    entry for entry in held[item_id] if entry.casefold() != folded
                ]
                held[item_id] = [*others, label] if item_id in add else others

    async def _store_label(
        self, library_id: str, label: str, *, add: set[int], remove: set[int]
    ) -> None:
        """Record a label Plex now holds on *add*, and holds no more on *remove*.

        The title keeps it too where its library's server leads, as a sync would.
        """
        server_id = library_server(library_id)
        for batch in batched(sorted(add | remove), CHUNK_SIZE, strict=False):
            async with self._access.database.write_session() as session:
                copies = CopyRepository(session)
                await copies.relabel(library_id, batch, label, add)
                await TermRepository(session).assign_many(
                    {
                        item_id: {TermKind.LABEL: lead.labels}
                        for item_id, lead in (await copies.leads(batch)).items()
                        if lead.server_id == server_id
                    }
                )

    def labels(
        self, library_id: str, media_type: MediaType, criteria: FilterGroup
    ) -> dict[str, str]:
        """The label a smart collection tests for each condition Plex cannot.

        Sources and the fields Plex lacks are both kept as labels on the
        items Overture finds them to match. Only Plex libraries have smart
        collections, so a library on another server needs none.
        """
        if not self._access.servers.plex(library_id):
            return {}
        return {
            condition.key: source_label(condition)
            for condition in criteria.source_conditions()
        } | {
            condition.key: condition_label(condition)
            for condition in criteria.field_conditions()
            if labelled_field(condition.field, ServerType.PLEX, media_type)
        }

    async def prune_labels(self, parts: Iterable[CollectionLibrary]) -> None:
        """Remove Overture's labels no smart collection filters on from *parts*.

        A library whose server refuses keeps them until the next change to a
        collection there, as an unused label changes no collection.
        """
        for part in parts:
            if self._access.servers.plex(part.library_id):
                await attempt(
                    f"Removing unused labels from library {part.library_id}",
                    self._prune_library(part.library_id, part.media_type),
                )

    async def _prune_library(self, library_id: str, media_type: MediaType) -> None:
        async with self._access.database.read_session() as session:
            kept = [
                label
                for label in await CollectionItemRepository(session).term_counts(
                    media_type, [library_id], TermKind.LABEL
                )
                if label.casefold().startswith(SOURCE_LABEL_PREFIX)
            ]
            if not kept:
                return
            used = {
                label.casefold()
                for row in await CollectionRepository(session).list_all()
                if row.rule is not None and row.rule.smart
                for part in row.libraries
                if part.library_id == library_id and part.criteria is not None
                for label in self.labels(
                    library_id, media_type, criteria_of(part)
                ).values()
            }
        await self.sync_labels(
            library_id,
            media_type,
            {label: set() for label in kept if label.casefold() not in used},
        )

    async def smart_query(
        self, scope: LibraryScope, order: CollectionOrder, limit: int | None
    ) -> str:
        """Label what Plex cannot test, then compile the query Plex evaluates."""
        library_id, media_type = scope.library_id, scope.media_type
        criteria, items = scope.criteria, scope.items
        labels = self.labels(library_id, media_type, criteria)
        if labels:
            context, resolved = await self.context(
                media_type,
                library_id,
                [criteria],
                items,
                collection_id=scope.collection_id,
            )
            fields = {
                condition.key: condition for condition in criteria.field_conditions()
            }
            await self.sync_labels(
                library_id,
                media_type,
                {
                    label: {
                        item.id
                        for item in evaluate(
                            items, FilterGroup(conditions=[fields[key]]), context
                        )
                    }
                    if key in fields
                    else set(resolved[key])
                    for key, label in labels.items()
                },
            )
        return await self.plex_filter(
            library_id, media_type, criteria, items, order, limit=limit, labels=labels
        )

    async def plex_filter(
        self,
        library_id: str,
        media_type: MediaType,
        criteria: FilterGroup,
        items: Sequence[CollectionItem],
        order: CollectionOrder,
        *,
        limit: int | None = None,
        labels: Mapping[str, str] = frozendict(),
    ) -> str:
        """Compile criteria into the query Plex evaluates.

        *items* are the library's, holding the values the criteria test, and
        *labels* stand for the conditions Plex cannot test (see :meth:`labels`).
        """
        smart = self._access.servers.smart(library_id)
        choices = {
            key: choice_keys(
                await self._access.libraries.filter_choices(library_id, media_type, key)
            )
            for key in tag_keys(criteria, media_type, labels)
        }
        # Plex's list of a field's values can leave out many its items hold,
        # such as most actors; an item holding the value names its key.
        for condition in criteria.field_conditions():
            if condition.key in labels:
                continue
            plex = plex_field(condition.field)
            key = plex.key_for(media_type)
            wanted = str(condition.value).casefold()
            # Keys are the values of keyed fields, and episodes hold an
            # episode field's values rather than their show.
            if (
                plex.type != "tag"
                or plex.keyed
                or key != plex.key
                or wanted in choices[key]
            ):
                continue
            holder_id = next(
                (
                    item.server_item_id
                    for item in items
                    if item.server_item_id
                    and wanted in _folded(field_value(item, condition.field))
                ),
                None,
            )
            if holder_id is not None:
                held = await smart.item_filter_choices(holder_id, key)
                choices[key] = {**choice_keys(held), **choices[key]}
        return compile_plex_query(
            criteria,
            media_type=media_type,
            order=order,
            limit=limit,
            choices=choices,
            labels=labels,
        )


def _folded(value: FieldValue) -> set[str]:
    """A tag field's values, folded."""
    return (
        {entry.casefold() for entry in value}
        if isinstance(value, Sequence) and not isinstance(value, str)
        else set()
    )
