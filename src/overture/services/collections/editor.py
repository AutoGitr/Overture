"""Changing one collection: creating, editing, membership, rules and removal."""

lazy from collections.abc import Iterable, Mapping
lazy from dataclasses import dataclass
lazy from typing import Any

lazy from sqlmodel.ext.asyncio.session import AsyncSession

lazy from overture.db.models.collection_rule import CollectionRule
lazy from overture.db.models.media_collection import MediaCollection
lazy from overture.db.stored import stored_id
lazy from overture.domain import (
    CollectionKind,
    MediaType,
)
lazy from overture.repositories.collections import CollectionRepository
lazy from overture.schemas.collections import (
    CollectionDeleteTarget,
    CollectionDetail,
    CollectionGroupPolicy,
    CollectionMembersUpdate,
    CollectionPolicyBase,
    CollectionRuleWrite,
    CollectionWrite,
)
lazy from overture.schemas.common import (
    Monitored,
    Status,
    StatusResponse,
)
lazy from overture.services.collection_policy.destinations import place_collection
lazy from overture.services.collection_policy.effective import CollectionPolicy
lazy from overture.services.collection_policy.locks import COLLECTIONS_LOCK
lazy from overture.services.collections.access import (
    MADE_BY_SET,
    SEPARATOR_KEPT,
    CollectionAccess,
)
lazy from overture.services.collections.copies import CollectionCopies
lazy from overture.services.collections.criteria import order_items
lazy from overture.services.collections.display import shown
lazy from overture.services.collections.membership import Membership, resolve_members
lazy from overture.services.collections.reader import CollectionReader
lazy from overture.services.collections.rules import (
    apply_libraries,
    library_criteria,
    managed_rule,
    refuse_taken,
    rule_columns,
    rule_read,
    sole_franchise,
)
lazy from overture.services.collections.sync_outcome import SyncOutcome
lazy from overture.services.collections.validation import CollectionValidator
lazy from overture.services.downloads.queue import DownloadQueue
lazy from overture.services.needs import apply_needs
lazy from overture.utils.errors import ConflictError, InvalidRequestError, UpstreamError
lazy from overture.utils.time import utc_now

#: Why a collection goes from the servers when someone deletes it.
_DELETED = "deleted in Overture"


def _kept_group(row: MediaCollection, body: CollectionWrite) -> str:
    """The group saving *body* leaves *row* in.

    Raises:
        InvalidRequestError: When it names none, or moves a collection its
            group's set or separator made: the set finds it by group, so in
            another it is no one's.
    """
    group = body.collection_group
    if group is None:
        raise InvalidRequestError("Choose a group for the collection")
    if row.id is None or group == row.group_name:
        return group
    if row.kind is CollectionKind.SEPARATOR or row.generated_value is not None:
        raise InvalidRequestError("Its group keeps it; it cannot move")
    return group


def _keeps_criteria(row: MediaCollection, body: CollectionRuleWrite) -> bool:
    """Whether *body* selects what *row*'s saved rule does."""
    criteria = {"libraries", "smart", "limit"}
    return rule_read(row).model_dump(include=criteria) == body.model_dump(
        include=criteria
    )


def _require_movies(
    tmdb_collection_id: int | None, media_types: Iterable[MediaType]
) -> None:
    """Refuse to link a collection that can hold no movie to a TMDB collection."""
    if tmdb_collection_id is not None and MediaType.MOVIE not in media_types:
        raise InvalidRequestError("TMDB collections hold movies only")


@dataclass(slots=True, frozen=True)
class CheckedSave:
    """A collection to save, found to be one that can be."""

    row: MediaCollection
    body: CollectionWrite
    #: The group it is saved in.
    group: str
    #: What each of its libraries holds.
    types: Mapping[str, MediaType]
    #: What changes in its rule.
    changes: dict[str, Any]
    #: What it follows once saved.
    policy: CollectionPolicy


class CollectionEditor:
    """Create, edit and remove collections; only syncs and removals reach the server.

    The ``*_locked`` methods expect the caller to hold
    :meth:`CollectionAccess.locked` for the collection.
    """

    def __init__(
        self,
        *,
        access: CollectionAccess,
        validator: CollectionValidator,
        membership: Membership,
        copies: CollectionCopies,
        reader: CollectionReader,
        downloads: DownloadQueue,
    ) -> None:
        self._access = access
        self._validator = validator
        self._membership = membership
        self._copies = copies
        self._reader = reader
        self._downloads = downloads

    # Saving

    async def create(self, body: CollectionWrite, *, generated_value: str) -> None:
        """Save a new collection for *generated_value* of its group's set."""
        async with self._access.asset_locks.acquire(COLLECTIONS_LOCK):
            row = MediaCollection(title=body.title, generated_value=generated_value)
            await self.save_locked(row, body)
        self._access.changed()

    async def update(
        self, collection_id: int, body: CollectionWrite
    ) -> CollectionDetail:
        """Save a collection and its rule in Overture; the next sync sends them."""
        async with self._access.locked(collection_id):
            async with self._access.database.read_session() as session:
                row = await self._access.require_managed(session, collection_id)
            if row.kind is CollectionKind.SEPARATOR:
                raise InvalidRequestError(SEPARATOR_KEPT)
            if row.generated_value is not None:
                if body.title != row.title:
                    raise InvalidRequestError(
                        "Its collection set titles this collection; edit the set"
                    )
                if body.rule is not None and not _keeps_criteria(row, body.rule):
                    raise InvalidRequestError(
                        "Its group's collection set decides its criteria; edit the set",
                    )
            relinked = await self.save_locked(row, body)
        self._access.updated(collection_id, titles=relinked)
        return await self._reader.get(collection_id)

    async def _refuse_taken(
        self, title: str, library_ids: Iterable[str], *, own: int | None = None
    ) -> None:
        """Refuse a title another collection has; the caller holds the listing lock."""
        async with self._access.database.read_session() as session:
            listed = await CollectionRepository(session).list_all()
        refuse_taken(title, library_ids, [row for row in listed if row.id != own])

    async def save_locked(
        self,
        row: MediaCollection,
        body: CollectionWrite,
        *,
        choices: CollectionPolicyBase | None = None,
    ) -> bool:
        """Save a new or stored collection as :meth:`check_locked` allows it.

        The next sync sends the changes. Returns whether the collection links
        titles by another TMDB collection than before.
        """
        save = await self.check_locked(row, body, choices=choices)
        async with self._access.database.write_session() as session:
            return await self.store(session, save)

    async def check_locked(
        self,
        row: MediaCollection,
        body: CollectionWrite,
        *,
        choices: CollectionPolicyBase | None = None,
        group: CollectionGroupPolicy | None = None,
    ) -> CheckedSave:
        """Check that a new or stored collection can be saved, storing nothing.

        The rule in *body* makes an unmanaged collection a managed one; without
        one, the fields set in *choices* change in the saved rule. *group* is
        what its group is to be saved with beside it.

        Raises:
            InvalidRequestError: For what its group, servers or sources cannot do.
            ConflictError: For a title another collection has.
        """
        rule = body.rule
        name = _kept_group(row, body)
        if rule is not None:
            types = await self._access.libraries.library_types(
                library.library_id for library in rule.libraries
            )
            changes = rule_columns(rule)
            settings = rule
        else:
            types = {part.library_id: part.media_type for part in row.libraries}
            changes = choices.model_dump(exclude_unset=True) if choices else {}
            settings = managed_rule(row).sqlmodel_update(changes)
        if body.title.casefold() != row.title.casefold() or not types.keys() <= set(
            row.library_ids
        ):
            await self._refuse_taken(body.title, types, own=row.id)
        _require_movies(body.tmdb_collection_id, types.values())
        async with self._access.database.read_session() as session:
            policy = await self._access.policy(
                session,
                group or await CollectionRepository(session).group(name),
                settings,
            )
        if rule is not None:
            self._validator.rule(types, rule, policy)
        elif choices is not None:
            self._validator.display(
                choices,
                types.values(),
                smart=row.kind is CollectionKind.SMART,
                servers=self._access.servers.server_types(types),
            )
        return CheckedSave(row, body, name, types, changes, policy)

    async def store(self, session: AsyncSession, save: CheckedSave) -> bool:
        """Store what :meth:`check_locked` allowed, in the caller's transaction.

        Returns whether the collection links titles by another TMDB collection
        than before.

        Raises:
            InvalidFormatError: For a template that cannot be filled in for it.
        """
        row, body, rule = save.row, save.body, save.body.rule
        new = row.id is None
        saved = row if row.id is None else await self._access.require(session, row.id)
        linked = saved.tmdb_collection_id
        saved.title = body.title
        saved.group = await CollectionRepository(session).ensure_group(save.group)
        saved.order_type = save.policy.order_type
        if rule is not None:
            if saved.rule and library_criteria(saved) != rule.libraries:
                # The next sync reads the description of its first list.
                saved.rule.source_summary = None
            saved.kind = CollectionKind.SMART if rule.smart else CollectionKind.REGULAR
            apply_libraries(
                saved,
                rule.libraries,
                save.types,
                spanning=self._access.servers.spanning,
            )
            saved.tmdb_collection_id = sole_franchise(rule.libraries) or linked
        # A new collection given no TMDB collection takes its criteria's.
        if body.tmdb_collection_id is not None or (
            not new and "tmdb_collection_id" in body.model_fields_set
        ):
            saved.tmdb_collection_id = body.tmdb_collection_id
        if saved.rule is None:
            session.add(saved)
            await session.flush()
            saved.rule = CollectionRule(collection_id=stored_id(saved))
            saved.summary = saved.sort_title = None
        saved.rule.sqlmodel_update(save.changes)
        # Refuses templates that cannot be filled in for it.
        shown(saved, save.policy)
        place_collection(saved, self._access.provider_registry)
        await apply_needs(session, collections=[saved])
        session.add(saved)
        return saved.tmdb_collection_id != linked

    # Removing

    async def _withdraw(self, row: MediaCollection, reason: str) -> SyncOutcome:
        """Delete a collection's copies from the servers.

        Raises:
            UpstreamError: When servers refused, once every other copy is gone.
        """
        outcome = SyncOutcome()
        await self._copies.withdraw(row, row.placed, outcome, reason)
        if outcome.errors:
            raise UpstreamError(outcome.errors)
        return outcome

    async def delete_locked(self, row: MediaCollection, reason: str) -> SyncOutcome:
        """Delete a collection from the servers and Overture for *reason*.

        Returns what that did on the servers.

        Raises:
            UpstreamError: When a server refused, which keeps the collection.
        """
        collection_id = stored_id(row)
        outcome = await self._withdraw(row, reason)
        async with self._access.database.write_session() as session:
            self._downloads.cancel(
                session, lambda target: target.collection_id == collection_id
            )
            await CollectionRepository(session).delete_ids([collection_id])
        await self._membership.prune_labels(row.libraries)
        self._access.changed()
        return outcome

    async def delete(
        self, collection_id: int, *, target: CollectionDeleteTarget = "both"
    ) -> StatusResponse:
        """Delete a collection and cancel its assets, preserving all media.

        Raises:
            ConflictError: When its group's set made it, since the set's
                next sync would make it again.
        """
        async with self._access.locked(collection_id):
            async with self._access.database.read_session() as session:
                row = await self._access.require_managed(session, collection_id)
            if row.generated_value is not None:
                raise ConflictError(MADE_BY_SET)
            if target == "server":
                await self._withdraw(row, _DELETED)
                self._access.changed()
            else:
                await self.delete_locked(row, _DELETED)
        return StatusResponse(status=Status.DELETED)

    # Members

    async def set_members(
        self, collection_id: int, body: CollectionMembersUpdate
    ) -> CollectionDetail:
        """Save members chosen by hand, in Overture; the next sync sends them."""
        async with self._access.locked(collection_id):
            async with self._access.database.read_session() as session:
                row = await self._access.require_managed(session, collection_id)
            if row.kind is CollectionKind.SMART:
                raise InvalidRequestError(
                    "Smart collection members are controlled by their criteria"
                )
            self._validator.order(
                body.order_type,
                row.media_types,
                smart=False,
                servers=self._access.servers.server_types(row.library_ids),
            )
            items = [
                item
                for part in row.libraries
                for item in await self._access.libraries.part_items(part)
            ]
            chosen = order_items(
                resolve_members(body.member_ids, items), body.order_type
            )
            # Each library's follow each other, as the next sync sends them.
            chosen.sort(key=lambda item: row.library_ids.index(item.library_id))
            async with self._access.database.write_session() as session:
                current = await self._access.require(session, collection_id)
                await CollectionRepository(session).replace_members(
                    collection_id, [item.id for item in chosen]
                )
                current.child_count = len(chosen)
                current.order_type = body.order_type
                current.members_chosen_at = utc_now()
                session.add(current)
        self._access.updated(collection_id, titles=True)
        return await self._reader.get(collection_id)

    # Selections and flags

    async def set_monitored(self, collection_id: int, *, monitored: bool) -> Monitored:
        """Set whether a collection is monitored."""
        async with self._access.database.write_session() as session:
            row = await self._access.require_managed(session, collection_id)
            row.monitored = monitored
            session.add(row)
        self._access.updated(collection_id, titles=False)
        return Monitored(monitored=monitored)
