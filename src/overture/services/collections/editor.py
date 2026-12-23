"""Changing one collection: creating, editing, membership, rules and removal."""

lazy from collections.abc import Collection, Iterable, Mapping, Sequence
lazy from dataclasses import asdict
lazy from http import HTTPStatus

lazy from sqlmodel.ext.asyncio.session import AsyncSession

lazy from overture.collection_rules.fields import kept_order
lazy from overture.db.models.media_collection import MediaCollection
lazy from overture.db.stored import stored_id
lazy from overture.domain import (
    AssetScope,
    CollectionKind,
    CollectionOrder,
    MediaType,
)
lazy from overture.media_servers.errors import MediaServerError
lazy from overture.media_servers.registry import ProviderRegistry
lazy from overture.repositories.collection_items import (
    CollectionItem,
    CollectionItemRepository,
)
lazy from overture.repositories.collections import CollectionRepository
lazy from overture.schemas.collections import (
    CollectionCreate,
    CollectionDeleteTarget,
    CollectionDetail,
    CollectionIdentity,
    CollectionMembersUpdate,
    CollectionPolicyBase,
    CollectionRuleWrite,
    CollectionUpdate,
)
lazy from overture.schemas.common import (
    BulkMonitorResponse,
    MonitoredResponse,
    Status,
    StatusResponse,
)
lazy from overture.services.collection_policy.copies import (
    CollectionCopy,
    CopyKey,
    copy_keys,
    copy_libraries,
)
lazy from overture.services.collection_policy.destinations import place_collection
lazy from overture.services.collection_policy.effective import CollectionPolicy
lazy from overture.services.collection_policy.locks import COLLECTIONS_LOCK
lazy from overture.services.collections.access import (
    MADE_BY_SET,
    SEPARATOR_KEPT,
    CollectionAccess,
)
lazy from overture.services.collections.criteria import order_items
lazy from overture.services.collections.display import (
    CollectionDisplay,
    saved_identity,
    shown_collection,
)
lazy from overture.services.collections.membership import Membership, resolve_members
lazy from overture.services.collections.reader import CollectionReader
lazy from overture.services.collections.rules import (
    apply_libraries,
    managed_rule,
    outdates_server,
    refuse_taken,
    rule_read,
    rule_row,
    sole_franchise,
)
lazy from overture.services.collections.sync_outcome import CopyChange
lazy from overture.services.collections.validation import CollectionValidator
lazy from overture.services.downloads.queue import DownloadQueue
lazy from overture.services.needs import apply_needs
lazy from overture.utils.errors import ConflictError, InvalidRequestError
lazy from overture.utils.time import utc_now

#: What a server copy holds: a title, or ``(server, item)`` for an item no
#: sync has stored yet.
type Held = int | tuple[int, str]


def _required_group(body: CollectionIdentity) -> str:
    """The group a managed collection names; every one belongs to a group.

    Raises:
        InvalidRequestError: When it names none.
    """
    if body.collection_group is None:
        raise InvalidRequestError("Choose a group for the collection")
    return body.collection_group


def _kept_group(row: MediaCollection, body: CollectionIdentity) -> str:
    """The group saving *body* leaves *row* in.

    Raises:
        InvalidRequestError: When it names none, or moves a collection its
            group's set or separator made: the set finds it by group, so in
            another it is no one's.
    """
    group = _required_group(body)
    if group != row.group_name and (
        row.kind is CollectionKind.SEPARATOR or row.generated_value is not None
    ):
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


def _server_ids(
    wanted: Mapping[str, list[CollectionItem]], library_ids: Collection[str]
) -> list[str]:
    """The server's IDs of what these libraries hold, in their order."""
    return [
        item.server_item_id
        for library_id, items in wanted.items()
        if library_id in library_ids
        for item in items
        if item.server_item_id
    ]


async def store_placement(
    session: AsyncSession,
    saved: MediaCollection,
    row: MediaCollection,
    registry: ProviderRegistry,
) -> None:
    """Store where *row*'s copies are as *saved*'s, held by no other collection.

    A server can give a collection it makes the ID of one it deleted:
    Jellyfin derives a BoxSet's from its folder, named after the title it
    was made with. Another collection still holding that ID holds a copy
    the server no longer has, so it lets go: an unmanaged one goes, as when
    a library sync finds its collection gone, and a managed one forgets the
    copy, which its next sync makes again.
    """
    placed = set(copy_keys(row.libraries)) - set(copy_keys(saved.libraries))
    save_placement(saved, row)
    place_collection(saved, registry)
    session.add(saved)
    repository = CollectionRepository(session)
    for other in await repository.holding(placed, besides=stored_id(saved)):
        if other.rule is None:
            await repository.delete_ids([stored_id(other)])
            continue
        released = await repository.clear_server_copies(
            stored_id(other), utc_now(), placed
        )
        place_collection(released, registry)
        session.add(released)


def save_placement(saved: MediaCollection, row: MediaCollection) -> None:
    """Store which server collection holds each library, and where it keeps it."""
    placed = {
        part.library_id: (part.server_item_id, part.server_path)
        for part in row.libraries
    }
    for part in saved.libraries:
        part.server_item_id, part.server_path = placed.get(
            part.library_id, (None, None)
        )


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
        display: CollectionDisplay,
        reader: CollectionReader,
        downloads: DownloadQueue,
    ) -> None:
        self._access = access
        self._validator = validator
        self._membership = membership
        self._display = display
        self._reader = reader
        self._downloads = downloads

    # Creating

    async def create(
        self, body: CollectionCreate, *, generated_value: str | None = None
    ) -> CollectionDetail:
        """Save a new collection in Overture; the next sync puts it on the server.

        *generated_value* marks a collection its group's set creates.
        """
        rule = body.rule
        types = await self._access.libraries.library_types(
            library.library_id for library in rule.libraries
        )
        group = _required_group(body)
        _require_movies(body.tmdb_collection_id, types.values())
        async with self._access.database.read_session() as session:
            policy = await self._access.policy(
                session,
                await CollectionRepository(session).group(body.collection_group),
                rule,
            )
        self._validator.rule(types, rule, policy)
        now = utc_now()
        row = MediaCollection(
            title=body.title,
            kind=CollectionKind.SMART if rule.smart else CollectionKind.REGULAR,
            generated_value=generated_value,
            unsynced=True,
            unsynced_members=True,
            last_synced_at=now,
            updated_at=now,
            tmdb_collection_id=body.tmdb_collection_id
            or sole_franchise(rule.libraries),
        )
        row.sqlmodel_update(asdict(shown_collection(row, body, policy)))
        apply_libraries(row, rule.libraries, types)
        async with self._access.asset_locks.acquire(COLLECTIONS_LOCK):
            await self._refuse_taken(body.title, types.keys())
            async with self._access.database.write_session() as session:
                row.group = await CollectionRepository(session).ensure_group(group)
                session.add(row)
                await session.flush()
                row.rule = rule_row(stored_id(row), rule)
                place_collection(row, self._access.provider_registry)
                await apply_needs(session, collections=[row])
                session.add(row)
        await self._access.changed()
        return await self._reader.get(stored_id(row))

    # Saving

    async def update(
        self, collection_id: int, body: CollectionUpdate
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
            relinked = await self.save_locked(row, body, rule=body.rule)
        await self._access.updated(collection_id, titles=relinked)
        return await self._reader.get(collection_id)

    async def _refuse_taken(
        self, title: str, library_ids: Iterable[str], *, own: int | None = None
    ) -> None:
        """Refuse a title another collection has; the caller holds the listing lock."""
        async with self._access.database.read_session() as session:
            listed = await CollectionRepository(session).list_listed()
        refuse_taken(title, library_ids, [row for row in listed if row.id != own])

    async def save_locked(
        self,
        row: MediaCollection,
        body: CollectionIdentity,
        *,
        rule: CollectionRuleWrite | None = None,
        choices: CollectionPolicyBase | None = None,
    ) -> bool:
        """Save what names a collection, and with it a *rule* or *choices* of its rule.

        Everything that can refuse the save is checked before any of it is
        stored. A *rule* makes an unmanaged collection a managed one; without
        one, the fields set in *choices* change in the saved rule. The next
        sync sends the changes. Returns whether the collection links titles
        by another TMDB collection than before.
        """
        group = _kept_group(row, body)
        if rule is not None:
            types = await self._access.libraries.library_types(
                library.library_id for library in rule.libraries
            )
            draft = rule_row(stored_id(row), rule)
            changes = draft.model_dump(exclude={"id", "collection_id"})
        else:
            types = {part.library_id: part.media_type for part in row.libraries}
            draft = managed_rule(row)
            changes = choices.model_dump(exclude_unset=True) if choices else {}
            draft.sqlmodel_update(changes)
        if body.title.casefold() != row.title.casefold() or not types.keys() <= set(
            row.library_ids
        ):
            await self._refuse_taken(body.title, types, own=stored_id(row))
        _require_movies(body.tmdb_collection_id, types.values())
        async with self._access.database.read_session() as session:
            policy = await self._access.policy(
                session, await CollectionRepository(session).group(group), draft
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
        shown = shown_collection(row, body, policy)
        async with self._access.database.write_session() as session:
            saved = await self._access.require(session, stored_id(row))
            linked = saved.tmdb_collection_id
            if saved.rule is None:
                saved.rule = draft
            else:
                saved.rule.sqlmodel_update(changes)
            if rule is not None:
                apply_libraries(saved, rule.libraries, types)
                saved.tmdb_collection_id = sole_franchise(rule.libraries) or linked
            if "tmdb_collection_id" in body.model_fields_set:
                saved.tmdb_collection_id = body.tmdb_collection_id
            saved.sqlmodel_update(asdict(shown))
            saved.group = await CollectionRepository(session).ensure_group(group)
            saved.unsynced = outdates_server(saved)
            saved.updated_at = utc_now()
            place_collection(saved, self._access.provider_registry)
            await apply_needs(session, collections=[saved])
            session.add(saved)
        return saved.tmdb_collection_id != linked

    async def send_locked(
        self, row: MediaCollection, policy: CollectionPolicy
    ) -> list[CopyChange]:
        """Send what a synced collection shows to its servers, and store it.

        Returns the server copies whose server refused it. The post-sync step
        records what the collection needs then.
        """
        shown = shown_collection(row, saved_identity(row), policy)
        refused = await self._display.push(row, shown)
        async with self._access.database.write_session() as session:
            saved = await self._access.require_managed(session, stored_id(row))
            saved.sqlmodel_update(asdict(shown))
            saved.updated_at = utc_now()
            session.add(saved)
        return refused

    # Removing

    async def delete_copies(self, copies: Iterable[CopyKey]) -> list[CopyKey]:
        """Delete server collections, by server and ID; return those deleted.

        An absent one counts as deleted. A copy on a server no longer
        configured is left for its return.
        """
        deleted: list[CopyKey] = []
        for key in dict.fromkeys(copies):
            if not self._access.provider_registry.configured_server_id(key.server_id):
                continue
            try:
                await self._access.provider_registry.collections(key.server_id).delete(
                    key.server_item_id
                )
            except MediaServerError as exc:
                if exc.upstream_status_code != HTTPStatus.NOT_FOUND:
                    raise
            deleted.append(key)
        return deleted

    async def delete_locked(
        self, row: MediaCollection
    ) -> list[tuple[int, tuple[str, ...]]]:
        """Delete a collection from the servers and Overture.

        Returns the server collections deleted, by server and libraries.
        """
        collection_id = stored_id(row)
        held = copy_libraries(row.copies)
        deleted = await self.delete_copies(held)
        async with self._access.database.write_session() as session:
            await self._downloads.cancel_assets(
                session, AssetScope(collection_id=collection_id)
            )
            await CollectionRepository(session).delete_ids([collection_id])
        await self._downloads.committed(session)
        await self._membership.prune_labels(row.libraries)
        await self._access.changed()
        return [(key.server_id, held[key]) for key in deleted]

    async def withhold_locked(
        self, row: MediaCollection
    ) -> list[tuple[int, tuple[str, ...]]]:
        """Remove a collection from the servers while keeping its Overture rule.

        Returns the server collections deleted, by server and libraries.
        """
        held = copy_libraries(row.copies)
        # A copy on a server no longer configured stays recorded for its return.
        deleted = await self.delete_copies(held)
        await self.forget_copies(row, deleted)
        await self._access.changed()
        return [(key.server_id, held[key]) for key in deleted]

    async def forget_copies(
        self, row: MediaCollection, gone: Collection[CopyKey]
    ) -> None:
        """Record that the servers hold these copies of *row* no more."""
        async with self._access.database.write_session() as session:
            saved = await CollectionRepository(session).clear_server_copies(
                stored_id(row), utc_now(), gone
            )
            place_collection(saved, self._access.provider_registry)
            session.add(saved)
        save_placement(row, saved)

    async def retire_libraries(
        self, row: MediaCollection
    ) -> list[tuple[int, tuple[str, ...]]]:
        """Finish removing libraries a save took out of the collection.

        Returns the server collections deleted, by server and libraries.
        """
        leaving = [part for part in row.libraries if part.criteria is None]
        if not leaving:
            return []
        # Jellyfin and Emby keep every library in one BoxSet, which stays
        # while any library that holds it does.
        staying = set(copy_keys(p for p in row.libraries if p.criteria is not None))
        held = copy_libraries(leaving)
        deleted = await self.delete_copies(key for key in held if key not in staying)
        ids = {part.library_id for part in leaving}
        async with self._access.database.write_session() as session:
            saved = await self._access.require(session, stored_id(row))
            saved.libraries = [p for p in saved.libraries if p.library_id not in ids]
            place_collection(saved, self._access.provider_registry)
            session.add(saved)
        row.libraries = [p for p in row.libraries if p.library_id not in ids]
        return [(key.server_id, held[key]) for key in deleted]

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
                await self.withhold_locked(row)
            else:
                await self.delete_locked(row)
        return StatusResponse(status=Status.DELETED)

    # Members

    async def place_members(
        self,
        row: MediaCollection,
        copies: Sequence[CollectionCopy],
        wanted: Mapping[str, list[CollectionItem]],
        order: CollectionOrder,
        *,
        append: bool,
    ) -> tuple[list[Held], list[CopyChange]]:
        """Make the ordered items, by library, the members of *copies* on their servers.

        Libraries saved apart on a server that spans them fold into one copy,
        and a library left with nothing to hold loses its own. Returns what
        the copies hold, each once, in order (see :meth:`held`), and what the
        sync did to each. A server that refuses its copy's sync is reported
        and leaves the others to go on; what it made before refusing stays
        placed, so the next sync finds it rather than making another, and
        its libraries keep the members Overture holds for them.
        """
        members: dict[Held, None] = {}
        changes: list[CopyChange] = []
        for copy in copies:
            try:
                held = await self._place_copy(
                    row, copy, wanted, order, changes, append=append
                )
            except MediaServerError as exc:
                changes.append(CopyChange.failed(copy, exc))
                held = await self.stored_members(row, copy)
            members.update(dict.fromkeys(held))
        return list(members), changes

    async def existing(
        self, row: MediaCollection, copy: CollectionCopy, *, smart: bool
    ) -> str | None:
        """Place *copy* in the server's collection of the title, if it holds one.

        Making a collection is one request a server can carry out and still
        fail, as on a timeout, so the collection made then is found here by
        its title before another is made. Only one of the same kind (*smart*
        or regular) that no Overture collection holds is taken. Returns the ID
        of the one taken.
        """
        found = await self._access.provider_registry.collections(copy.server_id).find(
            copy.lead.library_id, row.title, copy.lead.media_type
        )
        if found is None or found.smart is not smart:
            return None
        async with self._access.database.read_session() as session:
            if await CollectionRepository(session).find_server(
                copy.server_id, found.id
            ):
                return None
        copy.place(found.id, found.path)
        return found.id

    async def stored_members(
        self, row: MediaCollection, copy: CollectionCopy
    ) -> list[Held]:
        """The members Overture holds for *copy*'s libraries since its last sync.

        They stand for a copy whose server refused this sync.
        """
        async with self._access.database.read_session() as session:
            stored = await CollectionItemRepository(session).members(stored_id(row))
        return [item.id for item in stored if item.library_id in copy.library_ids]

    async def _place_copy(
        self,
        row: MediaCollection,
        copy: CollectionCopy,
        wanted: Mapping[str, list[CollectionItem]],
        order: CollectionOrder,
        changes: list[CopyChange],
        *,
        append: bool,
    ) -> list[Held]:
        """Make *copy* hold its libraries' wanted items; return what it holds.

        What it did goes to *changes*.
        """
        provider = self._access.servers.provider(copy.server_id)
        collections = self._access.provider_registry.collections(copy.server_id)
        libraries = copy.library_order
        ids = _server_ids(wanted, copy.library_ids)
        if await self.delete_copies(
            CopyKey(copy.server_id, identity) for identity in copy.surplus_ids
        ):
            changes.append(
                CopyChange(
                    copy.server_id,
                    libraries,
                    deleted="merged into the server's one collection for them",
                )
            )
        target = copy.server_item_id
        if target is None and ids:
            target = await self.existing(row, copy, smart=False)
        created = target is None
        if target is None:
            if not ids:
                changes.append(CopyChange(copy.server_id, libraries, absent=True))
                return []
            server = await collections.create(
                copy.lead.library_id, row.title, copy.lead.media_type, ids
            )
            target = server.id
            copy.place(target, server.path)
        elif not ids and not append:
            await self.delete_copies([CopyKey(copy.server_id, target)])
            copy.place(None)
            changes.append(
                CopyChange(
                    copy.server_id,
                    libraries,
                    deleted="no title there meets its rule any more",
                )
            )
            return []
        copy.place(target)
        write = await collections.set_members(
            target,
            ids,
            order=kept_order(
                order, provider.server_type, copy.lead.media_type, smart=False
            ),
            append=append,
        )
        changes.append(
            CopyChange(
                copy.server_id,
                libraries,
                created=created,
                added=0 if created else write.added,
                removed=write.removed,
                held=len(write.held),
            )
        )
        return await self.held(copy.server_id, write.held)

    async def held(self, server_id: int, server_item_ids: Sequence[str]) -> list[Held]:
        """What a server's items are, in their order: titles, or items unknown yet.

        An item no sync has stored yet still counts, as that server's own.
        """
        async with self._access.database.read_session() as session:
            by_server_id = await CollectionItemRepository(
                session
            ).item_ids_by_server_id(server_id, server_item_ids)
        return [by_server_id.get(i, (server_id, i)) for i in server_item_ids]

    async def store_members(
        self,
        row: MediaCollection,
        members: Sequence[Held],
        order: CollectionOrder,
        *,
        kind: CollectionKind,
    ) -> None:
        """Store what the server copies hold now, and where they are.

        Its titles become its members; items no sync stored yet count too.
        """
        async with self._access.database.write_session() as session:
            current = await self._access.require(session, stored_id(row))
            await CollectionRepository(session).replace_members(
                stored_id(row),
                [
                    member
                    for member in dict.fromkeys(members)
                    if isinstance(member, int)
                ],
            )
            await store_placement(session, current, row, self._access.provider_registry)
            current.kind = kind
            current.child_count = len(set(members))
            current.order_type = order
            current.updated_at = utc_now()
            session.add(current)
        row.kind = kind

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
        await self._access.updated(collection_id, titles=True)
        return await self._reader.get(collection_id)

    # Copies

    async def replace_kind(self, row: MediaCollection, *, smart: bool) -> None:
        """Plex cannot convert a collection's kind, so its Plex copies are replaced.

        On another server a collection is regular either way.
        """
        if (row.kind is CollectionKind.SMART) == smart:
            return
        registry = self._access.provider_registry
        # A server that left MEDIA_SERVERS may be a Plex one, so its copy is let
        # go too: the sync after its return finds it by title, and replaces it.
        replaced = [
            part
            for part in row.libraries
            if self._access.servers.plex(part.library_id)
            or not registry.configured_server_id(part.server_id)
        ]
        await self.delete_copies(copy_keys(replaced))
        for part in replaced:
            part.server_item_id = part.server_path = None
        await self.record_placement(row)

    async def record_placement(self, row: MediaCollection) -> None:
        """Store where *row*'s copies are now."""
        async with self._access.database.write_session() as session:
            saved = await self._access.require(session, stored_id(row))
            await store_placement(session, saved, row, self._access.provider_registry)

    # Selections and flags

    async def set_monitored(
        self, collection_id: int, *, monitored: bool
    ) -> MonitoredResponse:
        """Set whether a collection is monitored."""
        async with self._access.database.write_session() as session:
            row = await self._access.require_managed(session, collection_id)
            row.monitored = monitored
            row.updated_at = utc_now()
            session.add(row)
        await self._access.publisher.broadcast(
            "collection.monitored",
            {"collection_id": collection_id, "monitored": monitored},
        )
        return MonitoredResponse(monitored=monitored)

    async def bulk_set_monitored(
        self, collection_ids: list[int], *, monitored: bool
    ) -> BulkMonitorResponse:
        """Set the monitored flag for multiple collections at once."""
        self._access.servers.require_collections()
        async with self._access.database.write_session() as db:
            updated = await CollectionRepository(db).bulk_set_monitored(
                collection_ids, monitored=monitored, timestamp=utc_now()
            )
        await self._access.changed()
        return BulkMonitorResponse(updated=updated)
