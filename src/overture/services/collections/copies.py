"""A collection's copies on the media servers, and what each was confirmed to have."""

lazy from collections.abc import (
    Awaitable,
    Callable,
    Collection,
    Iterable,
    Mapping,
    Sequence,
)
lazy from http import HTTPStatus

lazy from overture.collection_rules.fields import kept_order
lazy from overture.db.models.media_collection import CollectionCopy, MediaCollection
lazy from overture.db.stored import stored_id
lazy from overture.domain import CollectionKind, CollectionOrder
lazy from overture.media_servers.adapters import CollectionDetails, PlacedCollection
lazy from overture.media_servers.errors import MediaServerError
lazy from overture.repositories.collection_items import (
    CollectionItem,
    CollectionItemRepository,
)
lazy from overture.repositories.collections import CollectionRepository
lazy from overture.services.collection_policy.destinations import place_collection
lazy from overture.services.collection_policy.effective import CollectionPolicy
lazy from overture.services.collection_policy.locks import collection_lock
lazy from overture.services.collections.access import CollectionAccess
lazy from overture.services.collections.display import filtering, shown
lazy from overture.services.collections.state import choices
lazy from overture.services.collections.sync_outcome import CopyChange, SyncOutcome

#: What a server copy holds: a title, or ``(server, item)`` for an item no
#: sync has stored yet.
type Held = int | tuple[int, str]


#: Why a server that keeps one collection for all its libraries loses another.
_MERGED = "merged into the server's one collection for them"


class CollectionCopies:
    """Find, make, fill and delete the server copies of a managed collection.

    Every method expects the caller to hold :meth:`CollectionAccess.locked` for
    the collection. What a server did is stored as soon as it did it, on the
    copy and on the *row* given, so nothing that fails later loses it. One
    server that refuses a request is reported and leaves the others to go on.
    """

    def __init__(self, *, access: CollectionAccess) -> None:
        self._access = access
        self._registry = access.provider_registry
        self._servers = access.servers

    # Finding

    async def refresh(self, collection_id: int, outcome: SyncOutcome) -> None:
        """Match the stored copies of a collection to those its servers hold now."""
        async with self._access.database.read_session() as session:
            row = await self._access.require_managed(session, collection_id)
        await self._forget_gone(row)
        await self._join(row, outcome)
        await self._take_over(row, outcome)

    async def _forget_gone(self, row: MediaCollection) -> None:
        """Forget the copies deleted on their server, so a sync makes them anew.

        A server sync forgets them too, but a collection's own sync may come
        first. Only a server's answer forgets a copy: one that cannot answer
        keeps it, and the sync's write to it reports why.
        """
        for copy in row.placed:
            provider = self._registry.find(copy.server_id)
            if provider is None:
                continue
            try:
                held = await provider.collections.exists(copy.held_id)
            except MediaServerError:
                continue
            if not held:
                await self._forget(row, copy)

    async def _join(self, row: MediaCollection, outcome: SyncOutcome) -> None:
        """Make one copy of those on a server that keeps one for all its libraries.

        A database upgraded from a release that kept them apart has several.
        One whose server collection the server refuses to delete stays apart.
        """
        servers = [
            provider.server_id
            for provider in self._registry.providers()
            if provider.server_type.collections_span_libraries
        ]
        for server_id in servers:
            copies = sorted(
                (copy for copy in row.copies if copy.server_id == server_id),
                key=lambda copy: copy.server_item_id is None,
            )
            if len(copies) <= 1:
                continue
            kept, *others = copies
            refused = await self.withdraw(row, others, outcome, _MERGED)
            joined = {copy.id for copy in others} - refused
            async with self._access.database.write_session() as session:
                saved = await self._access.require(session, stored_id(row))
                saved.join_copies(kept.id, joined)
                session.add(saved)
            row.join_copies(kept.id, joined)

    async def _take_over(self, row: MediaCollection, outcome: SyncOutcome) -> None:
        """Hold, where the collection has no copy, the server's one of it.

        A server keeps the collections Overture made on it, such as before it
        left MEDIA_SERVERS, and a title names one collection in a library.
        Jellyfin and Emby also make a collection for each TMDB franchise
        themselves, under their own name for it. The unmanaged collection the
        last sync listed with the title or franchise goes, so the server has
        one collection, and the sync sends it this one's choices. One more in
        another library of a server that keeps one for all of them goes there
        too.
        """
        waiting = [c for c in self._servers.copies(row) if c.server_item_id is None]
        free = {library_id for copy in waiting for library_id in copy.library_ids}
        if not free:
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
                and not free.isdisjoint(other.library_ids)
            ]
        for listed in others:
            async with self._access.asset_locks.acquire(collection_lock(listed.id)):
                async with self._access.database.read_session() as session:
                    # Read again under its lock: a sync may have moved or
                    # adopted it.
                    other = await CollectionRepository(session).get(stored_id(listed))
                if other is None or other.rule is not None:
                    continue
                for theirs in other.placed:
                    libraries = free.intersection(theirs.library_ids)
                    mine = next(
                        (c for c in waiting if libraries & set(c.library_ids)), None
                    )
                    if mine is None:
                        continue
                    if mine.server_item_id is None:
                        await self._hold(
                            row,
                            mine,
                            PlacedCollection(theirs.held_id, theirs.server_path),
                            smart=theirs.smart,
                        )
                    else:
                        await self._merge(other, theirs, outcome)
                    free -= libraries

    async def _merge(
        self, other: MediaCollection, copy: CollectionCopy, outcome: SyncOutcome
    ) -> None:
        """Delete another collection's *copy*, as the server's one here replaces it.

        While the server refuses, it stays listed as one Overture does not manage.
        """
        if not await self.withdraw(other, [copy], outcome, _MERGED):
            async with self._access.database.write_session() as session:
                await CollectionRepository(session).delete_ids([stored_id(other)])

    async def held_titles(self, copies: Iterable[CollectionCopy]) -> set[Held]:
        """What *copies* hold on their servers now."""
        titles: set[Held] = set()
        for copy in copies:
            if copy.server_item_id is not None:
                collections = self._registry.get(copy.server_id).collections
                held = await collections.member_ids(copy.server_item_id)
                titles.update(await self._held(copy.server_id, held))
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
        append: Collection[int | None],
    ) -> list[Held]:
        """Make the ordered items, by library, the members of *copies* on their servers.

        One whose ID *append* names keeps the members it has beside them. One whose
        libraries are left with nothing to hold goes. Returns what the copies
        hold, in order (see :meth:`_held`).
        """

        async def place(copy: CollectionCopy) -> list[Held]:
            return await self._place_regular(
                row, copy, wanted, order, outcome, append=copy.id in append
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

    async def place_empty(
        self,
        row: MediaCollection,
        copies: Sequence[CollectionCopy],
        outcome: SyncOutcome,
    ) -> None:
        """Keep *copies* on their servers, empty."""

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
                CopyChange(copy.server_id, copy.library_ids, created=created)
            )
            return []

        await self._place_each(row, copies, outcome, place)

    async def _place_each(
        self,
        row: MediaCollection,
        copies: Sequence[CollectionCopy],
        outcome: SyncOutcome,
        place: Callable[[CollectionCopy], Awaitable[list[Held]]],
    ) -> list[Held]:
        """*place* every copy, and return what they hold.

        The libraries of a copy whose server refused keep the members Overture
        holds for them since their last sync.
        """
        members: list[Held] = []
        for copy in copies:
            try:
                members += await place(copy)
            except MediaServerError as exc:
                outcome.failed(copy, exc)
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

        Plex cannot convert a collection's kind, so one of the other kind than
        *smart* says is replaced.

        Making a collection is one request a server can carry out and still
        fail, as on a timeout, so the collection made then is found here by
        its title before another is made. Only one of the same kind that no
        Overture collection holds is taken.
        """
        if copy.server_item_id is not None:
            if copy.smart is smart:
                return copy.server_item_id, False
            await self._delete(row, copy)
        provider = self._registry.get(copy.server_id)
        found = await provider.collections.find(copy.lead.library_id, row.title)
        if found is not None and found.smart is smart:
            async with self._access.database.read_session() as session:
                holder = await CollectionRepository(session).find_server(
                    copy.server_id, found.id
                )
            if holder is None:
                await self._hold(row, copy, found, smart=smart)
                return found.id, False
        made = await make()
        await self._hold(row, copy, made, smart=smart)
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
        ids = [
            item.server_item_id
            for library_id, items in wanted.items()
            if library_id in copy.library_ids
            for item in items
            if item.server_item_id
        ]
        if not ids and not append and copy.server_item_id is not None:
            await self._delete(row, copy)
            outcome.deleted(copy, "no title there meets its rule any more")
            return []
        if not ids and copy.server_item_id is None:
            outcome.changes.append(
                CopyChange(copy.server_id, copy.library_ids, absent=True)
            )
            return []
        target, created = await self._placed(
            row,
            copy,
            lambda: collections.create(
                copy.lead.library_id, row.title, copy.lead.media_type, ids
            ),
            smart=False,
        )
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
                copy.library_ids,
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
                copy.library_ids,
                created=created,
                added=len(after - before),
                removed=len(before - after),
                held=len(after),
            )
        )
        return await self._held(copy.server_id, held)

    # Showing

    async def send(
        self,
        row: MediaCollection,
        copies: Sequence[CollectionCopy],
        policy: CollectionPolicy,
        outcome: SyncOutcome,
    ) -> None:
        """Send what a synced collection shows to the servers holding *copies*.

        Each server keeps what it can: the order falls back to the default
        where it cannot keep it, and only Plex copies are smart. The title,
        sort title and summary are Overture's: each is written, and one without
        a value is handed back to the server.
        """
        text = shown(row, policy)
        for copy in copies:
            if copy.server_item_id is None:
                continue
            provider = self._registry.get(copy.server_id)
            try:
                await provider.collections.update_details(
                    copy.server_item_id,
                    copy.lead.library_id,
                    CollectionDetails(
                        title=row.title,
                        summary=text.summary or "",
                        sort_title=text.sort_title or "",
                        mode=policy.collection_mode,
                        order=kept_order(
                            policy.order_type,
                            provider.server_type,
                            copy.lead.media_type,
                            smart=copy.smart,
                        ),
                        smart=copy.smart,
                        visible_home=policy.visible_home,
                        visible_shared=policy.visible_shared,
                        visible_library=policy.visible_library,
                        filtering=filtering(policy, smart=copy.smart),
                        empty=row.kind is CollectionKind.SEPARATOR,
                    ),
                )
            except MediaServerError as exc:
                outcome.failed(copy, exc)

    # Removing

    async def withdraw(
        self,
        row: MediaCollection,
        copies: Iterable[CollectionCopy],
        outcome: SyncOutcome,
        reason: str,
    ) -> set[int | None]:
        """Delete *copies* from their servers for *reason*, whichever refuse.

        A copy on a server no longer configured is left for its return. Returns
        the IDs of the copies whose server refused.
        """
        refused: set[int | None] = set()
        for copy in copies:
            if (
                copy.server_item_id is None
                or self._registry.find(copy.server_id) is None
            ):
                continue
            try:
                await self._delete(row, copy)
            except MediaServerError as exc:
                outcome.failed(copy, exc)
                refused.add(copy.id)
            else:
                outcome.deleted(copy, reason)
        return refused

    async def _delete(self, row: MediaCollection, copy: CollectionCopy) -> None:
        """Delete a copy from its server, where an absent one counts as deleted."""
        try:
            await self._registry.get(copy.server_id).collections.delete(copy.held_id)
        except MediaServerError as exc:
            if exc.upstream_status_code != HTTPStatus.NOT_FOUND:
                raise
        await self._forget(row, copy)

    async def retire_libraries(
        self, row: MediaCollection, outcome: SyncOutcome
    ) -> None:
        """Finish removing the libraries a save took out of the collection.

        A copy goes once none of its libraries stay; Jellyfin and Emby keep
        every library in one, which stays while any of them does.
        """
        leaving = [
            copy
            for copy in row.copies
            if all(part.criteria is None for part in copy.libraries)
        ]
        refused = await self.withdraw(
            row, leaving, outcome, "the collection no longer spans that library"
        )
        async with self._access.database.write_session() as session:
            saved = await self._access.require(session, stored_id(row))
            for spanned in (saved, row):
                for part in spanned.libraries:
                    if part.criteria is None and part.copy_id not in refused:
                        spanned.remove_library(part)
            place_collection(saved, self._registry)
            session.add(saved)

    # Storing

    async def store_members(
        self,
        row: MediaCollection,
        copies: Iterable[CollectionCopy],
        members: Sequence[Held],
        order: CollectionOrder,
        outcome: SyncOutcome,
    ) -> None:
        """Store what the server *copies* hold now.

        Its titles become its members; items no sync stored yet count too.
        Members chosen by hand wait only for the servers that refused them.
        """
        held = dict.fromkeys(members)
        refused = outcome.refused()
        sent = {copy.id for copy in copies if copy.library_ids not in refused}
        async with self._access.database.write_session() as session:
            current = await self._access.require(session, stored_id(row))
            await CollectionRepository(session).replace_members(
                stored_id(row), [member for member in held if isinstance(member, int)]
            )
            current.child_count = len(held)
            current.order_type = order
            for copy in current.copies:
                if copy.id in sent:
                    copy.members_sent_at = row.members_chosen_at
            session.add(current)

    async def confirm(
        self,
        row: MediaCollection,
        policy: CollectionPolicy,
        copies: Iterable[CollectionCopy],
        outcome: SyncOutcome,
        *,
        names: Callable[[str], bool],
    ) -> None:
        """Record what a sync under *policy* left each of *copies* with.

        A copy whose server took it has the choices *names* says were sent; one
        whose server refused keeps what it had, with the reason. The steps that
        end a sync run without the collection's lock, so it, or the copy the
        server held, can be gone by then.
        """
        refused = outcome.refused()
        async with self._access.database.write_session() as session:
            saved = await CollectionRepository(session).get(stored_id(row))
            if saved is None:
                return
            stored = {copy.id: copy for copy in saved.copies}
            for copy in copies:
                current = stored.get(copy.id)
                if current is None or current.server_item_id != copy.server_item_id:
                    continue
                current.problem = refused.get(copy.library_ids)
                if current.problem is None:
                    sent = choices(row, policy, copy, plex=self._servers.is_plex(copy))
                    current.applied = {
                        **(current.applied or {}),
                        **{name: sent[name] for name in sent if names(name)},
                    }
            session.add(saved)

    async def _hold(
        self,
        row: MediaCollection,
        copy: CollectionCopy,
        placed: PlacedCollection,
        *,
        smart: bool,
    ) -> None:
        """Record that *placed* is *copy* on its server, and no other collection's."""
        await self._release(copy.server_id, placed.id)
        async with self._access.database.write_session() as session:
            saved = await self._access.require(session, stored_id(row))
            for current in saved.copies:
                if current.id == copy.id:
                    current.hold(placed.id, placed.path, smart=smart)
            place_collection(saved, self._registry)
            session.add(saved)
        copy.hold(placed.id, placed.path, smart=smart)

    async def _release(self, server_id: int, server_item_id: str) -> None:
        """Have the collection holding a server collection hold it no more.

        A server can give a collection it makes the ID of one it deleted:
        Jellyfin derives a BoxSet's from its folder, named after the title it
        was made with. One still holding that ID holds a copy the server no
        longer has: an unmanaged collection goes, as when a library sync finds
        it gone, and a managed one forgets the copy, which its next sync makes
        again.
        """
        async with self._access.database.read_session() as session:
            holder = await CollectionRepository(session).find_server(
                server_id, server_item_id
            )
        if holder is None:
            return
        if holder.rule is None:
            async with self._access.database.write_session() as session:
                await CollectionRepository(session).delete_ids([stored_id(holder)])
            return
        for copy in holder.placed:
            if (copy.server_id, copy.server_item_id) == (server_id, server_item_id):
                await self._forget(holder, copy)

    async def _forget(self, row: MediaCollection, copy: CollectionCopy) -> None:
        """Record that the server holds *copy* no more."""
        async with self._access.database.write_session() as session:
            saved = await CollectionRepository(session).forget_copies(
                stored_id(row), {stored_id(copy)}
            )
            place_collection(saved, self._registry)
            session.add(saved)
        copy.forget()
