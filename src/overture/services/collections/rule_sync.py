"""Bringing one managed collection's server copies in line with its rule."""

lazy from overture.db.models.collection_rule import CollectionRule
lazy from overture.db.models.media_collection import MediaCollection
lazy from overture.db.stored import stored_id
lazy from overture.domain import CollectionKind, SyncMode
lazy from overture.repositories.collection_items import (
    CollectionItemRepository,
)
lazy from overture.repositories.collections import CollectionRepository
lazy from overture.services.collection_policy.effective import (
    CollectionPolicy,
    out_of_season,
)
lazy from overture.services.collections.access import CollectionAccess, LibraryScope
lazy from overture.services.collections.copies import CollectionCopies
lazy from overture.services.collections.membership import Membership
lazy from overture.services.collections.post_sync import PostSync
lazy from overture.services.collections.rules import (
    criteria_of,
    library_criteria,
    managed_rule,
)
lazy from overture.services.collections.sources import SourceResolver
lazy from overture.services.collections.sync_outcome import SyncOutcome
lazy from overture.utils.failures import Failure, attempt, failure_reason
lazy from overture.utils.time import local_now, utc_now


class RuleSync:
    """Resolve a rule's members and make them the server collections'."""

    def __init__(
        self,
        *,
        access: CollectionAccess,
        membership: Membership,
        copies: CollectionCopies,
        post_sync: PostSync,
        sources: SourceResolver,
    ) -> None:
        self._access = access
        self._membership = membership
        self._copies = copies
        self._post_sync = post_sync
        self._sources = sources

    async def sync(self, collection_id: int) -> SyncOutcome:
        """Make the servers' copies what the rule selects, then run its other steps.

        Returns what the sync did on each server.
        """
        async with self._access.locked(collection_id):
            async with self._access.database.read_session() as session:
                items = CollectionItemRepository(session)
                row = await self._access.require_managed(session, collection_id)
                rule = managed_rule(row)
                policy = await self._access.policy(session, row.group, rule)
                scopes = [
                    await LibraryScope.read(
                        items,
                        part.library_id,
                        part.media_type,
                        criteria_of(part),
                        collection_id=collection_id,
                    )
                    for part in row.libraries
                    if part.criteria is not None
                ]
            # The sync retires the libraries the collection leaves.
            parts = list(row.libraries)
            # Labels go unused when a rule changes, and stay until a sync takes it.
            changed = row.unsynced or not rule.last_synced_at or rule.last_error
            try:
                await self._refresh_source_summary(rule, row)
                await self._copies.refresh(row)
                result = await self._apply(row, rule, policy, scopes)
                result.library_names = await self._access.libraries.library_names(
                    part.library_id for part in parts
                )
                # A skipped or refused server copy still lacks the changes; a
                # collection without one is withheld until it is active or
                # large enough.
                synced = not result.errors and (not result.skipped or not row.copies)
                if synced and changed:
                    await self._membership.prune_labels(parts)
                await self._record(collection_id, result.errors, synced=synced)
            except Exception as exc:
                await self._record(collection_id, failure_reason(exc), synced=False)
                raise
        if not result.skipped and not result.withheld:
            result.failed_steps = await self._post_sync.run(collection_id)
            if result.failed_steps:
                await self._record(collection_id, result.errors, synced=False)
        return result

    async def _record(
        self, collection_id: int, error: str | None, *, synced: bool
    ) -> None:
        """Record how a sync ended; *synced* once the servers hold every change.

        The steps after membership run without the collection's lock, so it can
        be gone by then.
        """
        async with self._access.database.write_session() as session:
            row = await CollectionRepository(session).get(collection_id)
            if row is None or row.rule is None:
                return
            row.rule.last_synced_at = utc_now()
            row.rule.last_error = error
            if synced:
                row.unsynced = row.unsynced_members = False
            session.add(row)

    async def _apply(
        self,
        row: MediaCollection,
        rule: CollectionRule,
        policy: CollectionPolicy,
        scopes: list[LibraryScope],
    ) -> SyncOutcome:
        """Withhold a collection its set or season leaves out, else sync it."""
        start, end = policy.active_start_mmdd, policy.active_end_mmdd
        today = local_now(self._access.app_config.tzinfo).date()
        inactive = out_of_season(policy, today)
        if inactive and not policy.delete_when_inactive and not row.deselected:
            return SyncOutcome(
                skipped=True,
                held_back=f"out of season, as it runs {start} to {end}; "
                "left on the servers as it is",
            )
        outcome = SyncOutcome()
        outcome.deleted(
            await self._copies.retire_libraries(row),
            "the collection no longer spans that library",
        )
        if row.deselected:
            await self._withhold(row, outcome, "its group's set no longer selects it")
        elif inactive:
            await self._withhold(
                row, outcome, f"out of season, as it runs {start} to {end}"
            )
        elif row.kind is CollectionKind.SEPARATOR:
            await self._copies.place_empty(row, outcome)
        elif rule.smart:
            await self._sync_smart(row, rule, policy, scopes, outcome)
        else:
            await self._sync_regular(row, rule, policy, scopes, outcome)
        if not outcome.skipped and not outcome.withheld:
            outcome.record(await self._copies.send(row, policy))
        return outcome

    async def _withhold(
        self, row: MediaCollection, outcome: SyncOutcome, reason: str
    ) -> None:
        """Take the collection off every server for *reason*, keeping it in Overture."""
        outcome.withheld = True
        if row.copies:
            outcome.deleted(await self._copies.withhold(row), reason)
        else:
            outcome.held_back = f"kept off the servers: {reason}"

    async def _sync_smart(
        self,
        row: MediaCollection,
        rule: CollectionRule,
        policy: CollectionPolicy,
        scopes: list[LibraryScope],
        outcome: SyncOutcome,
    ) -> None:
        """Have Plex evaluate its copies; Overture evaluates other servers' copies.

        Only Plex keeps smart collections, so on another server the collection
        is a regular one holding what the same criteria select.
        """
        await self._copies.replace_kind(row, smart=True)
        by_library = {scope.library_id: scope for scope in scopes}
        copies = self._access.servers.copies(row)
        smart = [
            copy for copy in copies if self._access.servers.plex(copy.lead.library_id)
        ]
        regular = [copy for copy in copies if copy not in smart]

        async def query(library_id: str) -> str:
            return await self._membership.smart_query(
                by_library[library_id], policy.order_type, rule.item_limit
            )

        members = await self._copies.place_smart(row, smart, query, outcome)
        if regular:
            libraries = {library for copy in regular for library in copy.library_ids}
            wanted = await self._membership.wanted_in(
                [scope for scope in scopes if scope.library_id in libraries],
                order=policy.order_type,
                limit=rule.item_limit,
            )
            members += await self._copies.place_members(
                row, regular, wanted, policy.order_type, outcome, append=False
            )
        kind = CollectionKind.SMART if smart else CollectionKind.REGULAR
        await self._copies.store_members(row, members, policy.order_type, kind=kind)

    async def _sync_regular(
        self,
        row: MediaCollection,
        rule: CollectionRule,
        policy: CollectionPolicy,
        scopes: list[LibraryScope],
        outcome: SyncOutcome,
    ) -> None:
        """Make the servers' copies hold the members Overture selects."""
        wanted = await self._membership.wanted_in(
            scopes, order=policy.order_type, limit=rule.item_limit
        )
        append = (
            policy.sync_mode is SyncMode.APPEND and row.kind is not CollectionKind.SMART
        )
        if append and row.unsynced_members:
            # Members chosen in Overture since the last sync replace the server's.
            chosen = {item.id for items in wanted.values() for item in items}
            async with self._access.database.read_session() as session:
                current = await CollectionItemRepository(session).members(
                    stored_id(row)
                )
            for item in current:
                if item.id not in chosen and item.library_id in wanted:
                    wanted[item.library_id].append(item)
            append = False
        member_count = len({item.id for items in wanted.values() for item in items})
        if append and member_count < policy.minimum_items:
            titles = {item.id for items in wanted.values() for item in items}
            member_count = len(titles | await self._copies.held_titles(row))
        if member_count < policy.minimum_items:
            below = (
                f"{member_count} of the {policy.minimum_items} titles its minimum needs"
            )
            if policy.delete_below_minimum and row.copies:
                await self._withhold(row, outcome, below)
                return
            outcome.skipped = True
            outcome.held_back = f"{below}; " + (
                "left on the servers as it is" if row.copies else "not created"
            )
            return
        await self._copies.replace_kind(row, smart=False)
        members = await self._copies.place_members(
            row,
            self._access.servers.copies(row),
            wanted,
            policy.order_type,
            outcome,
            append=append,
        )
        await self._copies.store_members(
            row, members, policy.order_type, kind=CollectionKind.REGULAR
        )

    async def _refresh_source_summary(
        self, rule: CollectionRule, row: MediaCollection
    ) -> None:
        """Keep the summary of the rule's first list current for templates.

        A lookup that fails keeps the last summary rather than failing the sync.
        """
        summary = await attempt(
            f"Reading the source summary of {row.title}",
            self._sources.summary(library_criteria(row)),
        )
        if isinstance(summary, Failure) or summary == rule.source_summary:
            return
        rule.source_summary = summary
        async with self._access.database.write_session() as session:
            saved = await session.get_one(CollectionRule, rule.id)
            saved.source_summary = summary
            session.add(saved)
