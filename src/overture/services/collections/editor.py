"""Changing one collection: creating, editing, membership, rules and removal."""

lazy from collections.abc import Iterable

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
lazy from overture.services.collection_policy.copies import (
    copy_libraries,
)
lazy from overture.services.collection_policy.destinations import place_collection
lazy from overture.services.collection_policy.locks import COLLECTIONS_LOCK
lazy from overture.services.collections.access import (
    MADE_BY_SET,
    SEPARATOR_KEPT,
    CollectionAccess,
)
lazy from overture.services.collections.copies import CollectionCopies
lazy from overture.services.collections.criteria import order_items
lazy from overture.services.collections.display import show
lazy from overture.services.collections.membership import Membership, resolve_members
lazy from overture.services.collections.reader import CollectionReader
lazy from overture.services.collections.rules import (
    apply_libraries,
    managed_rule,
    outdates_server,
    refuse_taken,
    rule_columns,
    rule_read,
    sole_franchise,
)
lazy from overture.services.collections.sync_outcome import HeldCopies
lazy from overture.services.collections.validation import CollectionValidator
lazy from overture.services.downloads.queue import DownloadQueue
lazy from overture.services.needs import apply_needs
lazy from overture.utils.errors import ConflictError, InvalidRequestError
lazy from overture.utils.time import utc_now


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

    async def create(
        self, body: CollectionWrite, *, generated_value: str | None = None
    ) -> CollectionDetail:
        """Save a new collection in Overture; the next sync puts it on the server.

        *generated_value* marks a collection its group's set creates.
        """
        if body.rule is None:
            raise InvalidRequestError("Choose what the collection holds")
        row = MediaCollection(
            title=body.title,
            kind=CollectionKind.SMART if body.rule.smart else CollectionKind.REGULAR,
            generated_value=generated_value,
            unsynced=True,
            unsynced_members=True,
            updated_at=utc_now(),
        )
        async with self._access.asset_locks.acquire(COLLECTIONS_LOCK):
            await self.save_locked(row, body)
        self._access.changed()
        return await self._reader.get(stored_id(row))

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
        """Save a new or stored collection, and with it a rule or *choices* of its own.

        Everything that can refuse the save is checked before any of it is
        stored. The rule in *body* makes an unmanaged collection a managed one;
        without one, the fields set in *choices* change in the saved rule. The
        next sync sends the changes. Returns whether the collection links titles
        by another TMDB collection than before.
        """
        rule, new = body.rule, row.id is None
        group = _kept_group(row, body)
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
                session, await CollectionRepository(session).group(group), settings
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
        async with self._access.database.write_session() as session:
            saved = (
                row if row.id is None else await self._access.require(session, row.id)
            )
            linked = saved.tmdb_collection_id
            saved.title = body.title
            saved.group = await CollectionRepository(session).ensure_group(group)
            show(saved, policy)
            if rule is not None:
                apply_libraries(saved, rule.libraries, types)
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
            saved.rule.sqlmodel_update(changes)
            saved.unsynced = outdates_server(saved)
            saved.updated_at = utc_now()
            place_collection(saved, self._access.provider_registry)
            await apply_needs(session, collections=[saved])
            session.add(saved)
        return saved.tmdb_collection_id != linked

    # Removing

    async def delete_locked(self, row: MediaCollection) -> HeldCopies:
        """Delete a collection from the servers and Overture.

        Returns the server collections deleted.
        """
        collection_id = stored_id(row)
        deleted = await self._copies.delete(copy_libraries(row.libraries))
        async with self._access.database.write_session() as session:
            self._downloads.cancel(
                session, lambda target: target.collection_id == collection_id
            )
            await CollectionRepository(session).delete_ids([collection_id])
        await self._membership.prune_labels(row.libraries)
        self._access.changed()
        return deleted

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
                await self._copies.withhold(row)
            else:
                await self.delete_locked(row)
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
                current.unsynced = current.unsynced_members = outdates_server(current)
                current.updated_at = utc_now()
                session.add(current)
        self._access.updated(collection_id, titles=True)
        return await self._reader.get(collection_id)

    # Selections and flags

    async def set_monitored(self, collection_id: int, *, monitored: bool) -> Monitored:
        """Set whether a collection is monitored."""
        async with self._access.database.write_session() as session:
            row = await self._access.require_managed(session, collection_id)
            row.monitored = monitored
            row.updated_at = utc_now()
            session.add(row)
        self._access.updated(collection_id, titles=False)
        return Monitored(monitored=monitored)
