"""Bringing one managed collection's server copies in line with its rule."""

lazy from overture.db.models.collection_rule import CollectionRule
lazy from overture.db.models.media_collection import CollectionCopy, MediaCollection
lazy from overture.db.stored import stored_id
lazy from overture.domain import CollectionKind, CopyState, SyncMode
lazy from overture.repositories.collection_items import (
    CollectionItem,
    CollectionItemRepository,
)
lazy from overture.repositories.collections import CollectionRepository
lazy from overture.services.collection_policy.effective import (
    CollectionPolicy,
    out_of_season,
)
lazy from overture.services.collections.access import CollectionAccess, LibraryScope
lazy from overture.services.collections.copies import CollectionCopies, Held
lazy from overture.services.collections.membership import Membership
lazy from overture.services.collections.post_sync import PostSync
lazy from overture.services.collections.rules import (
    criteria_of,
    library_criteria,
    managed_rule,
)
lazy from overture.services.collections.sources import SourceResolver
lazy from overture.services.collections.state import STEP_CHOICES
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
        servers = self._access.servers
        outcome = SyncOutcome()
        async with self._access.locked(collection_id):
            try:
                await self._copies.refresh(collection_id, outcome)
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
                outcome.library_names = await self._access.libraries.library_names(
                    part.library_id for part in parts
                )
                # Labels go unused when a rule changes, and stay until every
                # server takes it.
                changed = rule.last_error is not None or any(
                    servers.standing(row, policy, copy).state is not CopyState.SYNCED
                    for copy in servers.copies(row)
                )
                await self._refresh_source_summary(rule, row)
                await self._apply(row, policy, scopes, outcome)
                copies = servers.copies(row)
                # A copy left as it is lacks the changes; one that is not there
                # lacks nothing while the collection is kept off its server.
                settled = [
                    copy
                    for copy in copies
                    if not outcome.skipped or copy.server_item_id is None
                ]
                await self._copies.confirm(
                    row,
                    policy,
                    settled,
                    outcome,
                    names=lambda name: name not in STEP_CHOICES,
                )
                if changed and settled == copies and not outcome.errors:
                    await self._membership.prune_labels(parts)
                await self._record(collection_id, outcome.errors)
            except Exception as exc:
                await self._record(collection_id, failure_reason(exc))
                raise
        if not outcome.skipped and not outcome.withheld:
            failed = await self._post_sync.run(collection_id)
            outcome.failed_steps = [
                f"{step} failed: {reason}" for step, reason in failed.items()
            ]
            await self._copies.confirm(
                row,
                policy,
                copies,
                outcome,
                names=lambda name: (
                    name in STEP_CHOICES and STEP_CHOICES[name] not in failed
                ),
            )
            if failed:
                await self._record(collection_id, outcome.errors)
        return outcome

    async def _record(self, collection_id: int, error: str | None) -> None:
        """Record how a sync ended.

        The steps after membership run without the collection's lock, so it can
        be gone by then.
        """
        async with self._access.database.write_session() as session:
            row = await CollectionRepository(session).get(collection_id)
            if row is None or row.rule is None:
                return
            row.rule.last_synced_at = utc_now()
            row.rule.last_error = error
            session.add(row)

    async def _apply(
        self,
        row: MediaCollection,
        policy: CollectionPolicy,
        scopes: list[LibraryScope],
        outcome: SyncOutcome,
    ) -> None:
        """Withhold a collection its set or season leaves out, else sync it."""
        start, end = policy.active_start_mmdd, policy.active_end_mmdd
        today = local_now(self._access.app_config.tzinfo).date()
        inactive = out_of_season(policy, today)
        if inactive and not policy.delete_when_inactive and not row.deselected:
            outcome.skipped = True
            outcome.held_back = (
                f"out of season, as it runs {start} to {end}; "
                "left on the servers as it is"
            )
            return
        await self._copies.retire_libraries(row, outcome)
        # One a server would not delete stays as it is until it does.
        copies = [
            copy
            for copy in self._access.servers.copies(row)
            if copy.library_ids not in outcome.refused()
        ]
        if row.deselected:
            await self._withhold(row, outcome, "its group's set no longer selects it")
        elif inactive:
            await self._withhold(
                row, outcome, f"out of season, as it runs {start} to {end}"
            )
        elif row.kind is CollectionKind.SEPARATOR:
            await self._copies.place_empty(row, copies, outcome)
        elif managed_rule(row).smart:
            await self._sync_smart(row, copies, policy, scopes, outcome)
        else:
            await self._sync_regular(row, copies, policy, scopes, outcome)
        if not outcome.skipped and not outcome.withheld:
            await self._copies.send(row, copies, policy, outcome)

    async def _withhold(
        self, row: MediaCollection, outcome: SyncOutcome, reason: str
    ) -> None:
        """Take the collection off every server for *reason*, keeping it in Overture."""
        outcome.withheld = True
        if row.placed:
            await self._copies.withdraw(row, row.placed, outcome, reason)
            self._access.changed()
        else:
            outcome.held_back = f"kept off the servers: {reason}"

    async def _sync_smart(
        self,
        row: MediaCollection,
        copies: list[CollectionCopy],
        policy: CollectionPolicy,
        scopes: list[LibraryScope],
        outcome: SyncOutcome,
    ) -> None:
        """Have Plex evaluate its copies; Overture evaluates other servers' copies.

        Only Plex keeps smart collections, so on another server the collection
        is a regular one holding what the same criteria select.
        """
        by_library = {scope.library_id: scope for scope in scopes}
        smart = [copy for copy in copies if self._access.servers.is_plex(copy)]
        regular = [copy for copy in copies if copy not in smart]

        async def query(library_id: str) -> str:
            return await self._membership.smart_query(
                by_library[library_id], policy.order_type, managed_rule(row).item_limit
            )

        members = await self._copies.place_smart(row, smart, query, outcome)
        if regular:
            libraries = {library for copy in regular for library in copy.library_ids}
            wanted = await self._membership.wanted_in(
                [scope for scope in scopes if scope.library_id in libraries],
                order=policy.order_type,
                limit=managed_rule(row).item_limit,
            )
            members += await self._copies.place_members(
                row, regular, wanted, policy.order_type, outcome, append=set()
            )
        await self._copies.store_members(
            row, copies, members, policy.order_type, outcome
        )

    async def _sync_regular(
        self,
        row: MediaCollection,
        copies: list[CollectionCopy],
        policy: CollectionPolicy,
        scopes: list[LibraryScope],
        outcome: SyncOutcome,
    ) -> None:
        """Make the servers' copies hold the members Overture selects."""
        wanted = await self._membership.wanted_in(
            scopes, order=policy.order_type, limit=managed_rule(row).item_limit
        )
        append: set[int | None] = set()
        # What a smart collection held was its criteria's to choose, not added to.
        if policy.sync_mode is SyncMode.APPEND and not any(
            copy.smart for copy in copies
        ):
            append = {copy.id for copy in copies if not row.awaits_members(copy)}
            if awaiting := {
                library_id
                for copy in copies
                if row.awaits_members(copy)
                for library_id in copy.library_ids
            }:
                await self._add_chosen(row, awaiting, wanted)
        titles: set[Held] = {item.id for items in wanted.values() for item in items}
        if append and len(titles) < policy.minimum_items:
            titles |= await self._copies.held_titles(
                copy for copy in copies if copy.id in append
            )
        if len(titles) < policy.minimum_items:
            below = (
                f"{len(titles)} of the {policy.minimum_items} titles its minimum needs"
            )
            if policy.delete_below_minimum and row.placed:
                await self._withhold(row, outcome, below)
                return
            outcome.skipped = True
            outcome.held_back = f"{below}; " + (
                "left on the servers as it is" if row.placed else "not created"
            )
            return
        members = await self._copies.place_members(
            row, copies, wanted, policy.order_type, outcome, append=append
        )
        await self._copies.store_members(
            row, copies, members, policy.order_type, outcome
        )

    async def _add_chosen(
        self,
        row: MediaCollection,
        library_ids: set[str],
        wanted: dict[str, list[CollectionItem]],
    ) -> None:
        """Add the members chosen by hand in *library_ids* to those *wanted* there."""
        async with self._access.database.read_session() as session:
            chosen = await CollectionItemRepository(session).members(stored_id(row))
        for library_id in library_ids & wanted.keys():
            held = {item.id for item in wanted[library_id]}
            wanted[library_id] += [
                item
                for item in chosen
                if item.library_id == library_id and item.id not in held
            ]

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
