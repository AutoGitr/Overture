"""Separators: empty collections that head their group's collections on Plex."""

lazy from collections.abc import Sequence

lazy from sqlmodel.ext.asyncio.session import AsyncSession

lazy from overture.collection_rules.formats import (
    literal_template,
    separator_sort_title,
)
lazy from overture.db.models.collection_group import CollectionGroup
lazy from overture.db.models.collection_rule import CollectionRule
lazy from overture.db.models.media_collection import MediaCollection
lazy from overture.db.stored import stored_id
lazy from overture.domain import CollectionKind, MediaType
lazy from overture.repositories.collections import CollectionRepository
lazy from overture.schemas.collections import CollectionLibraryCriteria
lazy from overture.schemas.criteria import FilterGroup
lazy from overture.services.collection_policy.locks import (
    COLLECTIONS_LOCK,
    collection_lock,
)
lazy from overture.services.collections.access import CollectionAccess
lazy from overture.services.collections.editor import CollectionEditor
lazy from overture.services.collections.rule_sync import RuleSync
lazy from overture.services.collections.rules import (
    apply_libraries,
    managed_rule,
    refuse_taken,
)
lazy from overture.services.collections.sync_outcome import SyncOutcome

#: What a separator selects in each library: nothing, as it holds no members.
_NOTHING = FilterGroup()


def _takes_over(row: MediaCollection) -> bool:
    """Whether a separator of its title can make *row* its own, losing nothing."""
    return (
        row.rule is None and row.kind is CollectionKind.REGULAR and row.child_count == 0
    )


class CollectionSeparators:
    """Keep a group's separator as its setting and collections say.

    A separator is titled after its group, spans the libraries the group's
    collections do, holds no members and gets generated art. It is kept only
    while the group's sort titles start with the group's own, as with
    ``{group} {title}``, so its sort title, the template with an empty title,
    puts it right before them. Only Plex keeps empty collections, so other
    servers have none.
    """

    def __init__(
        self, *, access: CollectionAccess, editor: CollectionEditor, rules: RuleSync
    ) -> None:
        self._access = access
        self._editor = editor
        self._rules = rules

    async def apply(self, name: str) -> SyncOutcome | None:
        """Create, update or remove the separator of the group named *name*.

        Returns what that did on the servers; ``None`` when it has none to keep.

        Raises:
            NotFoundError: When there is no such group.
            ConflictError: When another collection in one of its libraries
                already has the group's name.
        """
        async with self._access.asset_locks.acquire(COLLECTIONS_LOCK):
            async with self._access.database.read_session() as session:
                group = await self._access.require_group(session, name)
                rows = await CollectionRepository(session).group_members(group)
                policy = await self._access.policy(session, group)
                await self.refuse_taken(session, group)
            separator = next(
                (row for row in rows if row.kind is CollectionKind.SEPARATOR), None
            )
            libraries = self._plex_libraries(rows)
            head = separator_sort_title(policy.sort_title_format, group.name)
            if not group.separator or not libraries or head is None:
                if separator is None:
                    return None
                async with self._access.asset_locks.acquire(
                    collection_lock(separator.id)
                ):
                    outcome = await self._editor.delete_locked(
                        separator, "its group has no separator to keep"
                    )
                outcome.library_names = await self._access.libraries.library_names(
                    separator.library_ids
                )
                return outcome
            collection_id = await self._save(
                group, separator, libraries, literal_template(head)
            )
        return await self._rules.sync(collection_id)

    def _plex_libraries(self, rows: Sequence[MediaCollection]) -> dict[str, MediaType]:
        """The libraries a group's collections span on Plex, the one with separators."""
        return {
            part.library_id: part.media_type
            for row in rows
            if row.kind is not CollectionKind.SEPARATOR
            for part in row.libraries
            if part.criteria is not None and self._access.servers.plex(part.library_id)
        }

    async def refuse_taken(self, session: AsyncSession, group: CollectionGroup) -> None:
        """Refuse a separator whose title a collection in its libraries already has.

        An empty one Overture does not manage is what a separator is on the
        server, such as one a library sync listed, so its sync takes it over.

        Raises:
            ConflictError: When the group's name is taken.
        """
        if not group.separator:
            return
        repo = CollectionRepository(session)
        refuse_taken(
            group.name,
            self._plex_libraries(await repo.group_members(group)),
            [
                row
                for row in await repo.list_all()
                if row.kind is not CollectionKind.SEPARATOR and not _takes_over(row)
            ],
        )

    async def _save(
        self,
        group: CollectionGroup,
        separator: MediaCollection | None,
        libraries: dict[str, MediaType],
        sort_title_format: str,
    ) -> int:
        """Store the separator as it should be, adding it if missing."""
        async with self._access.database.write_session() as session:
            row = (
                await CollectionRepository(session).get(stored_id(separator))
                if separator is not None
                else None
            )
            if row is None:
                row = MediaCollection(
                    title=group.name,
                    kind=CollectionKind.SEPARATOR,
                    group_id=group.id,
                )
                session.add(row)
                await session.flush()
                row.rule = CollectionRule(collection_id=stored_id(row))
            row.title = group.name
            apply_libraries(
                row,
                [
                    CollectionLibraryCriteria(library_id=key, criteria=_NOTHING)
                    for key in libraries
                ],
                libraries,
                spanning=self._access.servers.spanning,
            )
            managed_rule(row).sort_title_format = sort_title_format
            session.add(row)
            return stored_id(row)
