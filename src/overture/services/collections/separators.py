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
lazy from overture.services.collection_policy.locks import COLLECTIONS_LOCK
lazy from overture.services.collections.access import CollectionAccess
lazy from overture.services.collections.editor import CollectionEditor
lazy from overture.services.collections.rule_sync import RuleSync
lazy from overture.services.collections.rules import apply_libraries, title_taken
lazy from overture.services.collections.sync_outcome import SyncOutcome
lazy from overture.utils.errors import ConflictError
lazy from overture.utils.time import utc_now

#: What a separator selects in each library: nothing, as it holds no members.
_NOTHING = FilterGroup()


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
            ConflictError: When another collection in one of its libraries
                already has the group's name.
        """
        async with self._access.asset_locks.acquire(COLLECTIONS_LOCK):
            async with self._access.database.read_session() as session:
                repo = CollectionRepository(session)
                group = await repo.group(name)
                rows = await repo.group_members(group) if group else []
                policy = await self._access.policy(session, group)
                if group is not None:
                    await self.refuse_taken(session, group)
            separator = next(
                (row for row in rows if row.kind is CollectionKind.SEPARATOR), None
            )
            libraries = self._plex_libraries(rows)
            head = (
                separator_sort_title(policy.sort_title_format, group.name)
                if group is not None
                else None
            )
            if group is None or not group.separator or not libraries or head is None:
                if separator is None:
                    return None
                async with self._access.asset_locks.acquire(
                    f"collection:{separator.id}"
                ):
                    deleted = await self._editor.delete_locked(separator)
                outcome = SyncOutcome(
                    library_names=await self._access.libraries.library_names(
                        separator.library_ids
                    )
                )
                outcome.deleted(deleted, "its group has no separator to keep")
                return outcome
            sort_title_format = literal_template(head)
            if separator is None:
                collection_id = await self._save(
                    group, None, libraries, sort_title_format
                )
            else:
                async with self._access.asset_locks.acquire(
                    f"collection:{separator.id}"
                ):
                    collection_id = await self._save(
                        group, separator, libraries, sort_title_format
                    )
        return await self._rules.sync(collection_id)

    def _plex_libraries(self, rows: Sequence[MediaCollection]) -> dict[str, MediaType]:
        """The libraries a group's collections span on Plex, the one with separators."""
        return {
            part.library_id: part.media_type
            for row in rows
            if row.kind is not CollectionKind.SEPARATOR
            for part in row.libraries
            if part.criteria is not None
            and self._access.servers.configured(part.server_id)
            and self._access.servers.plex(part.library_id)
        }

    async def refuse_taken(self, session: AsyncSession, group: CollectionGroup) -> None:
        """Refuse a separator whose title a collection in its libraries already has.

        Raises:
            ConflictError: When the group's name is taken.
        """
        if not group.separator:
            return
        repo = CollectionRepository(session)
        libraries = self._plex_libraries(await repo.group_members(group))
        if any(
            row.kind is not CollectionKind.SEPARATOR
            and row.title.casefold() == group.name.casefold()
            and not libraries.keys().isdisjoint(row.library_ids)
            for row in await repo.list_listed()
        ):
            raise ConflictError(title_taken(group.name))

    async def discard(self, rows: Sequence[MediaCollection]) -> None:
        """Delete the separator among a group's *rows*.

        A separator heads its own group only, so it never moves to another.
        The caller holds the listing lock.
        """
        for row in rows:
            if row.kind is CollectionKind.SEPARATOR:
                async with self._access.asset_locks.acquire(f"collection:{row.id}"):
                    await self._editor.delete_locked(row)

    async def _save(
        self,
        group: CollectionGroup,
        separator: MediaCollection | None,
        libraries: dict[str, MediaType],
        sort_title_format: str | None,
    ) -> int:
        """Store the separator as it should be, adding it if missing."""
        async with self._access.database.write_session() as session:
            row = (
                await CollectionRepository(session).get(stored_id(separator))
                if separator is not None
                else None
            )
            created = row is None
            if row is None:
                row = MediaCollection(
                    kind=CollectionKind.SEPARATOR,
                    last_synced_at=utc_now(),
                    libraries=[],
                )
                row.group_id = group.id
            row.title = group.name
            row.updated_at = utc_now()
            apply_libraries(
                row,
                [
                    CollectionLibraryCriteria(library_id=key, criteria=_NOTHING)
                    for key in libraries
                ],
                libraries,
            )
            session.add(row)
            await session.flush()
            if created:
                row.rule = CollectionRule(collection_id=stored_id(row))
            if row.rule is not None:
                row.rule.sort_title_format = sort_title_format
            return stored_id(row)
