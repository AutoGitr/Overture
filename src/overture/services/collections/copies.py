"""A collection's copies on the media servers, and where Overture stores them."""

lazy from collections.abc import Awaitable, Callable, Collection, Mapping, Sequence
lazy from http import HTTPStatus

lazy from sqlmodel.ext.asyncio.session import AsyncSession

lazy from overture.collection_rules.fields import kept_order
lazy from overture.db.models.media_collection import MediaCollection
lazy from overture.db.stored import stored_id
lazy from overture.domain import CollectionKind, CollectionOrder
lazy from overture.media_servers.adapters import CollectionDetails, PlacedCollection
lazy from overture.media_servers.errors import MediaServerError
lazy from overture.repositories.collection_items import (
    CollectionItem,
    CollectionItemRepository,
)
lazy from overture.repositories.collections import CollectionRepository
lazy from overture.services.collection_policy.copies import (
    CollectionCopy,
    CopyKey,
    copy_keys,
    copy_libraries,
)
lazy from overture.services.collection_policy.destinations import place_collection
lazy from overture.services.collection_policy.effective import CollectionPolicy
lazy from overture.services.collection_policy.locks import collection_lock
lazy from overture.services.collections.access import CollectionAccess
lazy from overture.services.collections.display import show
lazy from overture.services.collections.sync_outcome import (
    CopyChange,
    HeldCopies,
    SyncOutcome,
)
lazy from overture.utils.time import utc_now

#: What a server copy holds: a title, or ``(server, item)`` for an item no
#: sync has stored yet.
type Held = int | tuple[int, str]


def _save_placement(saved: MediaCollection, row: MediaCollection) -> None:
    """Store which server collection holds each library, and where it keeps it."""
    placed = {
        part.library_id: (part.server_item_id, part.server_path)
        for part in row.libraries
    }
    for part in saved.libraries:
        part.server_item_id, part.server_path = placed.get(
            part.library_id, (None, None)
        )


class CollectionCopies:
    """Find, make, fill and delete the server collections of a managed collection.

    Every method expects the caller to hold :meth:`CollectionAccess.locked` for
    the collection, whose *row* it keeps in step with what is stored. One server
    that refuses a request is reported and leaves the others to go on.
    """

    def __init__(self, *, access: CollectionAccess) -> None:
        self._access = access
        self._registry = access.provider_registry
        self._servers = access.servers

    # Finding

    async def refresh(self, row: MediaCollection) -> None:
        """Match the copies *row* has to those its servers hold now."""
        await self._forget_gone(row)
        await self._take_over(row)

    async def _forget_gone(self, row: MediaCollection) -> None:
        """Forget the copies deleted on their server, so a sync makes them anew.

        A server sync forgets them too, but a collection's own sync may come
        first. Only a server's answer forgets a copy: one that cannot answer
        keeps it, and the sync's write to it reports why.
        """
        gone: set[CopyKey] = set()
        for key in copy_keys(row.copies):
            provider = self._registry.find(key.server_id)
            if provider is None:
                continue
            try:
                held = await provider.collections.exists(key.server_item_id)
            except MediaServerError:
                continue
            if not held:
                gone.add(key)
        if gone:
            await self._forget(row, gone)

    async def _take_over(self, row: MediaCollection) -> None:
        """Hold, where the collection has no copy, the server's one of it.

        A server keeps the collections Overture made on it, such as before it
        left MEDIA_SERVERS, and a title names one collection in a library.
        Jellyfin and Emby also make a collection for each TMDB franchise
        themselves, under their own name for it. The unmanaged collection the
        last sync listed with the title or franchise goes, so the server has
        one collection, and the sync sends it this one's choices.
        """
        waiting = {part.library_id for part in row.libraries if not part.server_item_id}
        if not waiting:
            return
        title = row.title.casefold()
        franchise = row.tmdb_collection_id
        async with self._access.database.read_session() as session:
            others = [
                other
                for other in await CollectionRepository(session).list_all()
                if other.rule is None
                and (
                    other.title.casefold() == title
                    or (franchise is not None and other.tmdb_collection_id == franchise)
                )
                and not waiting.isdisjoint(other.library_ids)
            ]
        for listed in others:
            async with (
                self._access.asset_locks.acquire(collection_lock(listed.id)),
                self._access.database.write_session() as session,
            ):
                # Read again under its lock: a sync may have moved or adopted it.
                other = await CollectionRepository(session).get(stored_id(listed))
                if other is None or other.rule is not None:
                    continue
                saved = await self._access.require(session, stored_id(row))
                held = {
                    part.library_id: (part.server_item_id, part.server_path)
                    for part in other.libraries
                    if part.library_id in waiting and part.server_item_id
                }
                if not held:
                    continue
                for part in saved.libraries:
                    if part.library_id in held:
                        part.server_item_id, part.server_path = held[part.library_id]
                if row.kind is not CollectionKind.SEPARATOR and any(
                    map(self._servers.plex, held)
                ):
                    # Plex's one of the other kind is replaced, not converted.
                    row.kind = saved.kind = other.kind
                place_collection(saved, self._registry)
                session.add(saved)
                await CollectionRepository(session).delete_ids([stored_id(other)])
                _save_placement(row, saved)
            waiting -= held.keys()

    async def held_titles(self, row: MediaCollection) -> set[Held]:
        """What the collection's copies hold on their servers now."""
        titles: set[Held] = set()
        for server_id, server_item_id in copy_keys(row.copies):
            if (provider := self._registry.find(server_id)) is not None:
                held = await provider.collections.member_ids(server_item_id)
                titles.update(await self._held(server_id, held))
        return titles

    async def _held(self, server_id: int, server_item_ids: Sequence[str]) -> list[Held]:
        """What a server's items are, in their order: titles, or items unknown yet.

        An item no sync has stored yet still counts, as that server's own.
        """
        async with self._access.database.read_session() as session:
            by_server_id = await CollectionItemRepository(
                session
            ).item_ids_by_server_id(server_id, server_item_ids)
        return [by_server_id.get(i, (server_id, i)) for i in server_item_ids]

    # Placing

    async def place_members(
        self,
        row: MediaCollection,
        copies: Sequence[CollectionCopy],
        wanted: Mapping[str, list[CollectionItem]],
        order: CollectionOrder,
        outcome: SyncOutcome,
        *,
        append: bool,
    ) -> list[Held]:
        """Make the ordered items, by library, the members of *copies* on their servers.

        Libraries saved apart on a server that spans them fold into one copy,
        and a library left with nothing to hold loses its own. Returns what
        the copies hold, in order (see :meth:`_held`).
        """

        async def place(copy: CollectionCopy) -> list[Held]:
            return await self._place_regular(
                row, copy, wanted, order, outcome, append=append
            )

        return await self._place_each(row, copies, outcome, place)

    async def place_smart(
        self,
        row: MediaCollection,
        copies: Sequence[CollectionCopy],
        query: Callable[[str], Awaitable[str]],
        outcome: SyncOutcome,
    ) -> list[Held]:
        """Make Plex's smart *copies* select by their library's *query*.

        Returns what they hold.
        """

        async def place(copy: CollectionCopy) -> list[Held]:
            return await self._place_smart(
                row, copy, await query(copy.lead.library_id), outcome
            )

        return await self._place_each(row, copies, outcome, place)

    async def place_empty(self, row: MediaCollection, outcome: SyncOutcome) -> None:
        """Keep an empty copy in each library."""

        async def place(copy: CollectionCopy) -> list[Held]:
            _, created = await self._placed(
                row,
                copy,
                lambda: self._registry.get(copy.server_id).collections.create(
                    copy.lead.library_id, row.title, copy.lead.media_type, []
                ),
                smart=False,
            )
            outcome.changes.append(
                CopyChange(copy.server_id, copy.library_order, created=created)
            )
            return []

        await self._place_each(row, self._servers.copies(row), outcome, place)
        await self._record_placement(row)

    async def _place_each(
        self,
        row: MediaCollection,
        copies: Sequence[CollectionCopy],
        outcome: SyncOutcome,
        place: Callable[[CollectionCopy], Awaitable[list[Held]]],
    ) -> list[Held]:
        """*place* every copy, and return what they hold.

        A server that refuses its copy's sync leaves the others to go on. What
        it made before refusing stays placed, so the next sync finds it rather
        than making another, and its libraries keep the members Overture holds
        for them since their last sync.
        """
        members: list[Held] = []
        for copy in copies:
            try:
                members += await place(copy)
            except MediaServerError as exc:
                outcome.changes.append(CopyChange.failed(copy, exc))
                async with self._access.database.read_session() as session:
                    stored = await CollectionItemRepository(session).members(
                        stored_id(row)
                    )
                members += [i.id for i in stored if i.library_id in copy.library_ids]
        return members

    async def _placed(
        self,
        row: MediaCollection,
        copy: CollectionCopy,
        make: Callable[[], Awaitable[PlacedCollection]],
        *,
        smart: bool,
    ) -> tuple[str, bool]:
        """The server's ID of *copy*, and whether this made it.

        Making a collection is one request a server can carry out and still
        fail, as on a timeout, so the collection made then is found here by
        its title before another is made. Only one of the same kind (*smart*
        or regular) that no Overture collection holds is taken.
        """
        if copy.server_item_id is not None:
            return copy.server_item_id, False
        provider = self._registry.get(copy.server_id)
        found = await provider.collections.find(copy.lead.library_id, row.title)
        if found is not None and found.smart is smart:
            async with self._access.database.read_session() as session:
                holder = await CollectionRepository(session).find_server(
                    copy.server_id, found.id
                )
            if holder is None:
                copy.place(found.id, found.path)
                return found.id, False
        made = await make()
        copy.place(made.id, made.path)
        return made.id, True

    async def _place_regular(
        self,
        row: MediaCollection,
        copy: CollectionCopy,
        wanted: Mapping[str, list[CollectionItem]],
        order: CollectionOrder,
        outcome: SyncOutcome,
        *,
        append: bool,
    ) -> list[Held]:
        """Make *copy* hold its libraries' wanted items; return what it holds."""
        provider = self._registry.get(copy.server_id)
        collections = provider.collections
        libraries = copy.library_order
        ids = [
            item.server_item_id
            for library_id, items in wanted.items()
            if library_id in copy.library_ids
            for item in items
            if item.server_item_id
        ]
        outcome.deleted(
            await self.delete(
                {
                    CopyKey(copy.server_id, identity): libraries
                    for identity in copy.surplus_ids
                }
            ),
            "merged into the server's one collection for them",
        )
        if not ids and copy.server_item_id is None:
            outcome.changes.append(CopyChange(copy.server_id, libraries, absent=True))
            return []
        if not ids and copy.server_item_id is not None and not append:
            outcome.deleted(
                await self.delete(
                    {CopyKey(copy.server_id, copy.server_item_id): libraries}
                ),
                "no title there meets its rule any more",
            )
            copy.place(None)
            return []
        target, created = await self._placed(
            row,
            copy,
            lambda: collections.create(
                copy.lead.library_id, row.title, copy.lead.media_type, ids
            ),
            smart=False,
        )
        # Every library a server's one collection spans is placed in it.
        copy.place(target)
        write = await collections.set_members(
            target,
            ids,
            order=kept_order(
                order, provider.server_type, copy.lead.media_type, smart=False
            ),
            append=append,
        )
        outcome.changes.append(
            CopyChange(
                copy.server_id,
                libraries,
                created=created,
                added=0 if created else write.added,
                removed=write.removed,
                held=len(write.held),
            )
        )
        return await self._held(copy.server_id, write.held)

    async def _place_smart(
        self,
        row: MediaCollection,
        copy: CollectionCopy,
        query: str,
        outcome: SyncOutcome,
    ) -> list[Held]:
        """Make Plex's smart *copy* select by *query*; return what it holds."""
        collections = self._registry.get(copy.server_id).collections
        lead = copy.lead
        smart = self._servers.smart(lead.library_id)
        target, created = await self._placed(
            row,
            copy,
            lambda: smart.create(lead.library_id, row.title, lead.media_type, query),
            smart=True,
        )
        before: set[str] = set()
        if not created:
            before = set(await collections.member_ids(target))
            await smart.update_filter(target, lead.library_id, lead.media_type, query)
        held = await collections.member_ids(target)
        after = set(held)
        outcome.changes.append(
            CopyChange(
                copy.server_id,
                copy.library_order,
                created=created,
                added=len(after - before),
                removed=len(before - after),
                held=len(after),
            )
        )
        return await self._held(copy.server_id, held)

    async def replace_kind(self, row: MediaCollection, *, smart: bool) -> None:
        """Plex cannot convert a collection's kind, so its Plex copies are replaced.

        On another server a collection is regular either way.
        """
        if (row.kind is CollectionKind.SMART) == smart:
            return
        # A server that left MEDIA_SERVERS may be a Plex one, so its copy is let
        # go too: the sync after its return finds it by title, and replaces it.
        replaced = [
            part
            for part in row.libraries
            if self._servers.plex(part.library_id)
            or self._registry.find(part.server_id) is None
        ]
        await self.delete(copy_libraries(replaced))
        for part in replaced:
            part.server_item_id = part.server_path = None
        await self._record_placement(row)

    # Showing

    async def send(
        self, row: MediaCollection, policy: CollectionPolicy
    ) -> list[CopyChange]:
        """Send what a synced collection shows to its servers, and store it.

        Each server keeps what it can: the order falls back to the default
        where it cannot keep it, and only Plex copies are smart. The title,
        sort title and summary are Overture's: each is written, and one without
        a value is handed back to the server. Returns the copies whose server
        refused them.
        """
        show(row, policy)
        refused: list[CopyChange] = []
        for copy in self._servers.copies(row):
            if copy.server_item_id is None:
                continue
            provider = self._registry.get(copy.server_id)
            smart = row.kind is CollectionKind.SMART and self._servers.plex(
                copy.lead.library_id
            )
            try:
                await provider.collections.update_details(
                    copy.server_item_id,
                    copy.lead.library_id,
                    CollectionDetails(
                        title=row.title,
                        summary=row.summary or "",
                        sort_title=row.sort_title or "",
                        mode=policy.collection_mode,
                        order=kept_order(
                            row.order_type,
                            provider.server_type,
                            copy.lead.media_type,
                            smart=smart,
                        ),
                        smart=smart,
                        visible_home=row.visible_home,
                        visible_shared=row.visible_shared,
                        visible_library=row.visible_library,
                        filtering=row.collection_filtering,
                        empty=row.kind is CollectionKind.SEPARATOR,
                    ),
                )
            except MediaServerError as exc:
                refused.append(CopyChange.failed(copy, exc))
        async with self._access.database.write_session() as session:
            saved = await self._access.require_managed(session, stored_id(row))
            show(saved, policy)
            saved.updated_at = utc_now()
            session.add(saved)
        return refused

    # Removing

    async def delete(self, copies: HeldCopies) -> HeldCopies:
        """Delete server collections; return those deleted.

        An absent one counts as deleted. A copy on a server no longer
        configured is left for its return.
        """
        deleted: dict[CopyKey, tuple[str, ...]] = {}
        for key, libraries in copies.items():
            provider = self._registry.find(key.server_id)
            if provider is None:
                continue
            try:
                await provider.collections.delete(key.server_item_id)
            except MediaServerError as exc:
                if exc.upstream_status_code != HTTPStatus.NOT_FOUND:
                    raise
            deleted[key] = libraries
        return deleted

    async def withhold(self, row: MediaCollection) -> HeldCopies:
        """Remove a collection from the servers while keeping its Overture rule.

        Returns the copies deleted. One on a server no longer configured stays
        recorded for its return.
        """
        deleted = await self.delete(copy_libraries(row.libraries))
        await self._forget(row, deleted.keys())
        self._access.changed()
        return deleted

    async def retire_libraries(self, row: MediaCollection) -> HeldCopies:
        """Finish removing libraries a save took out of the collection.

        Returns the copies deleted.
        """
        leaving = [part for part in row.libraries if part.criteria is None]
        if not leaving:
            return dict[CopyKey, tuple[str, ...]]()
        # Jellyfin and Emby keep every library in one BoxSet, which stays
        # while any library that holds it does.
        staying = set(copy_keys(p for p in row.libraries if p.criteria is not None))
        deleted = await self.delete(
            {
                key: libraries
                for key, libraries in copy_libraries(leaving).items()
                if key not in staying
            }
        )
        ids = {part.library_id for part in leaving}
        async with self._access.database.write_session() as session:
            saved = await self._access.require(session, stored_id(row))
            saved.libraries = [p for p in saved.libraries if p.library_id not in ids]
            place_collection(saved, self._registry)
            session.add(saved)
        row.libraries = [p for p in row.libraries if p.library_id not in ids]
        return deleted

    # Storing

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
        held = dict.fromkeys(members)
        async with self._access.database.write_session() as session:
            current = await self._access.require(session, stored_id(row))
            await CollectionRepository(session).replace_members(
                stored_id(row), [member for member in held if isinstance(member, int)]
            )
            await self._store_placement(session, current, row)
            current.kind = kind
            current.child_count = len(held)
            current.order_type = order
            current.updated_at = utc_now()
            session.add(current)
        row.kind = kind

    async def _record_placement(self, row: MediaCollection) -> None:
        """Store where *row*'s copies are now."""
        async with self._access.database.write_session() as session:
            saved = await self._access.require(session, stored_id(row))
            await self._store_placement(session, saved, row)

    async def _forget(self, row: MediaCollection, gone: Collection[CopyKey]) -> None:
        """Record that the servers hold these copies of *row* no more."""
        async with self._access.database.write_session() as session:
            saved = await CollectionRepository(session).clear_server_copies(
                stored_id(row), utc_now(), gone
            )
            place_collection(saved, self._registry)
            session.add(saved)
        _save_placement(row, saved)

    async def _store_placement(
        self, session: AsyncSession, saved: MediaCollection, row: MediaCollection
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
        _save_placement(saved, row)
        place_collection(saved, self._registry)
        session.add(saved)
        repository = CollectionRepository(session)
        for other in await repository.holding(placed, besides=stored_id(saved)):
            if other.rule is None:
                await repository.delete_ids([stored_id(other)])
                continue
            released = await repository.clear_server_copies(
                stored_id(other), utc_now(), placed
            )
            place_collection(released, self._registry)
            session.add(released)
