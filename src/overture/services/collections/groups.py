"""Collection groups: their names, shared policy, set and members."""

lazy import logging
lazy from collections.abc import Iterable
lazy from typing import Literal

lazy from sqlmodel.ext.asyncio.session import AsyncSession

lazy from overture.collection_rules.formats import (
    GROUPED_SORT_TITLE,
    separator_sort_title,
)
lazy from overture.db.models.collection_group import CollectionGroup
lazy from overture.db.models.media_collection import MediaCollection
lazy from overture.db.stored import stored_id
lazy from overture.domain import (
    SMART_CUSTOM_ORDER,
    CollectionKind,
    CollectionOrder,
    JobOutcome,
    MediaType,
)
lazy from overture.jobs.progress_log import Report
lazy from overture.repositories.collections import CollectionRepository
lazy from overture.repositories.saved_schedules import SavedScheduleRepository
lazy from overture.schemas.collections import (
    BulkCollectionOperationResult,
    CollectionGenerator,
    CollectionGroupDelete,
    CollectionGroupPolicy,
    CollectionGroupRead,
    CollectionGroupSet,
)
lazy from overture.schemas.common import Status, StatusResponse
lazy from overture.services.collection_policy.locks import (
    COLLECTIONS_LOCK,
    collection_lock,
)
lazy from overture.services.collections.access import CollectionAccess
lazy from overture.services.collections.adoption import CollectionAdoption
lazy from overture.services.collections.editor import CollectionEditor
lazy from overture.services.collections.rule_sync import RuleSync
lazy from overture.services.collections.rules import generator, group_name
lazy from overture.services.collections.separators import CollectionSeparators
lazy from overture.services.collections.set_runner import CollectionSets
lazy from overture.services.collections.validation import CollectionValidator
lazy from overture.services.needs import apply_needs
lazy from overture.utils.errors import (
    ConflictError,
    InvalidRequestError,
)
lazy from overture.utils.failures import Failure, attempt

logger = logging.getLogger(__name__)


async def _logged(
    outcome: JobOutcome,
    target: str,
    reason: str,
    /,
    **_: object,
) -> None:
    """Log what a set's run outside a sync could not save; the sync reports it again.

    The rest of a :class:`Report` is about a run, which this is outside of.
    """
    logger.warning("%s: %s %s", target, outcome.value, reason)


def _policy(row: CollectionGroup) -> CollectionGroupPolicy:
    """A saved group's defaults and its set."""
    return CollectionGroupPolicy(
        **row.model_dump(
            include=set(CollectionGroupPolicy.model_fields) - {"generator"}
        ),
        generator=generator(row),
    )


def filled(
    policy: CollectionGroupPolicy, defaults: CollectionGroupPolicy
) -> CollectionGroupPolicy:
    """*policy* with *defaults* wherever it leaves a choice at Default."""
    blank = {name for name, value in policy if value is None}
    return policy.model_copy(
        update=defaults.model_dump(include=blank - {"generator"})
        | {"separator": policy.separator or defaults.separator}
    )


class CollectionGroups:
    """Name, configure, sync and remove groups of collections."""

    def __init__(
        self,
        *,
        access: CollectionAccess,
        validator: CollectionValidator,
        editor: CollectionEditor,
        adoption: CollectionAdoption,
        sets: CollectionSets,
        rules: RuleSync,
        separators: CollectionSeparators,
    ) -> None:
        self._access = access
        self._validator = validator
        self._editor = editor
        self._adoption = adoption
        self._sets = sets
        self._rules = rules
        self._separators = separators

    async def names(self) -> list[str]:
        """Return the groups' names, as :meth:`read_all` orders them."""
        return [group.name for group in await self.read_all()]

    async def rename(self, name: str, replacement: str) -> StatusResponse:
        """Rename a group; its collections hold it by key, so they follow."""
        replacement = group_name(replacement)
        async with (
            self._access.asset_locks.acquire(COLLECTIONS_LOCK),
            self._access.database.write_session() as session,
        ):
            repo = CollectionRepository(session)
            group = await self._access.require_group(session, name)
            if replacement != group.name and await repo.group(replacement):
                raise ConflictError("A collection group with this name already exists")
            # Schedules name the groups they run, and keep running this one.
            await SavedScheduleRepository(session).rename_group(group.name, replacement)
            group.name = replacement
            session.add(group)
            await self._separators.refuse_taken(session, group)
        self._access.changed()
        return StatusResponse(status=Status.OK)

    async def delete(
        self, name: str, body: CollectionGroupDelete
    ) -> BulkCollectionOperationResult:
        """Remove a group only after each selected collection operation succeeds.

        Raises:
            InvalidRequestError: For a move into itself, or for a group
                holding collections when nothing says what happens to them.
        """
        if body.group is not None and body.group.casefold() == name.strip().casefold():
            raise InvalidRequestError("Move the collections to another group")
        result = BulkCollectionOperationResult()
        async with self._access.asset_locks.acquire(COLLECTIONS_LOCK):
            async with self._access.database.read_session() as session:
                group = await self._access.require_group(session, name)
                rows = await CollectionRepository(session).group_members(group)
            held = [row for row in rows if row.kind is not CollectionKind.SEPARATOR]
            if held and body.collections is None:
                raise InvalidRequestError(
                    "Choose what happens to the group's collections"
                )
            if body.collections in ("orphan", "both"):
                await self._release(held, body.collections, result.errors)
            if not result.errors:
                # A separator heads its own group only, so it goes with it, but
                # not before the rest has.
                separators = [r for r in rows if r.kind is CollectionKind.SEPARATOR]
                await self._release(separators, "both", result.errors)
            result.collection_ids = [
                collection_id
                for row in held
                if (collection_id := stored_id(row)) not in result.errors
            ]
            if not result.errors:
                await self._drop(stored_id(group), body.group)
        self._access.changed()
        return result

    async def _release(
        self,
        rows: list[MediaCollection],
        how: Literal["orphan", "both"],
        errors: dict[int, str],
    ) -> None:
        """Orphan or delete each collection, recording why in *errors* if it stays."""
        for row in rows:
            identity = stored_id(row)
            async with self._access.asset_locks.acquire(collection_lock(identity)):
                released = await attempt(
                    f"{how} of collection {identity}",
                    self._adoption.orphan_locked(identity, set_removed=True)
                    if how == "orphan"
                    else self._editor.delete_locked(row, "its group is deleted"),
                )
            if isinstance(released, Failure):
                errors[identity] = released.reason

    @staticmethod
    async def _free_set_collections(
        session: AsyncSession, group: CollectionGroup
    ) -> None:
        """Make the collections a group's set made its ordinary members.

        Without its set nothing makes or updates them, so they become editable
        and deletable as any collection the group holds.
        """
        for row in await CollectionRepository(session).group_members(group):
            if row.generated_value is None:
                continue
            row.leave_set()
            session.add(row)

    async def _drop(self, group_id: int, move_to: str | None) -> None:
        """Delete the group, first moving what it still holds into *move_to*."""
        async with self._access.database.write_session() as session:
            repo = CollectionRepository(session)
            group = await session.get_one(CollectionGroup, group_id)
            members = await repo.group_members(group)
            if move_to is not None:
                moved_to = await repo.ensure_group(move_to)
                for row in members:
                    row.group = moved_to
                    row.leave_set()
                    session.add(row)
                await session.flush()
                await apply_needs(session, collections=members)
            await session.delete(group)

    async def read_all(self) -> list[CollectionGroupRead]:
        """Return the groups by name, each with its set."""
        async with self._access.database.read_session() as session:
            groups = await CollectionRepository(session).groups()
        return [
            CollectionGroupRead(
                name=group.name,
                set=CollectionGroupSet(
                    dimension=saved.dimension, library_ids=saved.library_ids
                )
                if (saved := generator(group)) is not None
                else None,
            )
            for group in sorted(groups, key=lambda group: group.name.casefold())
        ]

    async def policy(self, name: str) -> CollectionGroupPolicy:
        """Return nullable group overrides, including for a new group."""
        async with self._access.database.read_session() as session:
            row = await CollectionRepository(session).group(name.strip())
        return CollectionGroupPolicy() if row is None else _policy(row)

    async def save_policy(
        self, name: str, body: CollectionGroupPolicy
    ) -> CollectionGroupPolicy:
        """Save group defaults without replacing explicit collection overrides.

        A set's collections are made or updated in Overture as it is saved,
        as a collection is; a sync puts them on the servers.
        """
        name = group_name(name)
        async with self._access.asset_locks.acquire(COLLECTIONS_LOCK):
            policy = await self.check_locked(name, body)
            async with self._access.database.write_session() as session:
                group = await self.store(session, name, policy)
        await self.settle(group)
        self._access.changed()
        return policy

    async def check_locked(
        self, name: str, body: CollectionGroupPolicy, joining: Iterable[str] = ()
    ) -> CollectionGroupPolicy:
        """Return *body* as the group *name* can save it.

        The caller holds the listing lock. *joining* names the libraries of a
        collection that is to join the group with it.

        Raises:
            InvalidRequestError: For what the group's servers or sources cannot do.
        """
        types = await self._access.libraries.library_types(joining)
        async with self._access.database.read_session() as session:
            repo = CollectionRepository(session)
            group = await repo.group(name)
            members = await repo.group_members(group) if group else []
            policy = await self._access.policy(session, body)
        held = {media_type for row in members for media_type in row.media_types}
        libraries = {library for row in members for library in row.library_ids}
        if (
            body.separator
            and separator_sort_title(policy.sort_title_format, name) is None
        ):
            saved_format = group.sort_title_format if group is not None else None
            # Turning a separator on gives the group sort titles it can head.
            # A sort title chosen in the same save is the user's, as is one
            # edited beside a separator that is already on: those are refused.
            if (group is not None and group.separator) or (
                body.sort_title_format != saved_format
            ):
                raise InvalidRequestError(
                    "A separator needs sort titles that start with the group's "
                    "name, such as {group} {title}; turn Separator off to sort "
                    "each collection by its own name",
                )
            body = body.model_copy(update={"sort_title_format": GROUPED_SORT_TITLE})
        if body.generator is not None:
            made = await self._access.libraries.library_types(
                body.generator.library_ids
            )
            self._validator.smart(made, smart=body.generator.smart)
            for library_id, media_type in made.items():
                self._validator.generator(library_id, media_type, body.generator)
            if body.generator.smart and body.order_type is CollectionOrder.CUSTOM:
                raise InvalidRequestError(SMART_CUSTOM_ORDER)
            types |= made
        held |= set(types.values())
        libraries |= types.keys()
        # An empty group may come to hold either, on any server, so it offers
        # what each can use.
        self._validator.display(
            body,
            held or tuple(MediaType),
            smart=False,
            servers=self._access.servers.server_types(libraries)
            or self._access.servers.configured_types(),
        )
        return body

    async def store(
        self, session: AsyncSession, name: str, policy: CollectionGroupPolicy
    ) -> CollectionGroup:
        """Store the group *name* with what :meth:`check_locked` returned for it."""
        row = await CollectionRepository(session).ensure_group(name)
        if policy.generator is None and row.generator is not None:
            await self._free_set_collections(session, row)
        row.sqlmodel_update(policy.model_dump(exclude={"generator"}))
        row.generator = (
            policy.generator.model_dump(mode="json")
            if policy.generator is not None
            else None
        )
        session.add(row)
        await session.flush()
        await self._separators.refuse_taken(session, row)
        return row

    async def settle(self, group: CollectionGroup) -> None:
        """Bring the collections of a group just stored in line with it."""
        if (made := generator(group)) is not None:
            await self._run_set(group, made, _logged)
        await self._access.needs.apply_collections()

    async def _run_set(
        self, group: CollectionGroup, saved: CollectionGenerator, report: Report
    ) -> set[int]:
        """Run the group's set as :meth:`CollectionSets.run` does.

        One that cannot run, as while TMDB does not answer, leaves its
        collections as they are for the next sync to run it again.
        """
        ran = await attempt(
            f"Running the set of {group.name}", self._sets.run(group, saved, report)
        )
        if isinstance(ran, Failure):
            await report(
                JobOutcome.ERROR,
                f"Group {group.name}",
                f"its set could not run: {ran.reason}",
                finished=False,
            )
            return set()
        return ran

    async def sync(
        self, name: str, report: Report, *, library_ids: list[str] | None = None
    ) -> None:
        """Run the group's set, if it is one, then sync every collection it holds.

        *library_ids* limits both to what touches those libraries; a set runs
        whole, because a value's collection spans its libraries. Each
        collection's outcome on each server goes to *report*.
        """
        async with self._access.database.read_session() as session:
            group = await self._access.require_group(session, name)
        made = generator(group)
        stale: set[int] = set()
        if made is not None and (
            library_ids is None or set(library_ids) & set(made.library_ids)
        ):
            stale = await self._run_set(group, made, report)
        async with self._access.database.read_session() as session:
            rows = [
                row
                for row in await CollectionRepository(session).list_all()
                if row.group_name == name
                and (
                    library_ids is None
                    or set(library_ids) & set(row.library_ids)
                    or row.id in stale
                )
            ]
        await report(
            JobOutcome.STARTED,
            f"Group {name}",
            f"syncing its {len(rows)} collection{'' if len(rows) == 1 else 's'}",
            finished=False,
        )
        await self._sync_rows(rows, report)
        outcome = await attempt(
            f"Syncing the separator of {name}", self._separators.apply(name)
        )
        if isinstance(outcome, Failure):
            await report(
                JobOutcome.ERROR, f"{name} separator", outcome.reason, finished=False
            )
        elif outcome is not None:
            await outcome.report(
                report, f"{name} separator", self._access.provider_registry
            )

    async def sync_collections(self, collection_ids: list[int], report: Report) -> None:
        """Sync these collections whole, whatever libraries a run covers."""
        async with self._access.database.read_session() as session:
            repo = CollectionRepository(session)
            rows = [
                row
                for collection_id in collection_ids
                if (row := await repo.get(collection_id)) is not None
            ]
        await self._sync_rows(rows, report)

    async def _sync_rows(self, rows: list[MediaCollection], report: Report) -> None:
        """Make the servers match each managed collection, reporting each outcome.

        A separator follows its group, which keeps it apart.
        """
        for row in rows:
            if row.rule is None or row.kind is CollectionKind.SEPARATOR:
                continue
            outcome = await attempt(
                f"Syncing collection {row.title}", self._rules.sync(stored_id(row))
            )
            if isinstance(outcome, Failure):
                await report(
                    JobOutcome.ERROR, row.title, outcome.reason, finished=False
                )
                continue
            await outcome.report(report, row.title, self._access.provider_registry)
