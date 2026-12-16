"""What the media servers show for a collection, by its policy."""

lazy from dataclasses import dataclass

lazy from overture.collection_rules.fields import kept_order
lazy from overture.collection_rules.formats import format_sort_title, format_summary
lazy from overture.db.models.collection_rule import CollectionRule
lazy from overture.db.models.media_collection import MediaCollection
lazy from overture.domain import (
    CollectionFiltering,
    CollectionKind,
    CollectionMode,
    CollectionOrder,
)
lazy from overture.media_servers.adapters import CollectionDetails
lazy from overture.media_servers.errors import MediaServerError
lazy from overture.schemas.collections import CollectionIdentity, CollectionRuleWrite
lazy from overture.services.collection_policy.effective import CollectionPolicy
lazy from overture.services.collections.access import CollectionAccess
lazy from overture.services.collections.sync_outcome import CopyChange


def saved_identity(row: MediaCollection) -> CollectionIdentity:
    """What names *row* as it is saved."""
    return CollectionIdentity(
        title=row.title,
        collection_group=row.group_name,
        tmdb_collection_id=row.tmdb_collection_id,
    )


@dataclass(slots=True, frozen=True)
class ShownCollection:
    """What the servers show for a collection; the collection stores the same."""

    title: str
    sort_title: str | None
    summary: str | None
    order_type: CollectionOrder
    collection_mode: CollectionMode
    collection_filtering: CollectionFiltering | None
    visible_home: bool
    visible_shared: bool
    visible_library: bool


def shown_collection(
    identity: CollectionIdentity,
    policy: CollectionPolicy,
    *,
    kind: CollectionKind,
    summary: str | None = None,
    source_summary: str | None = None,
) -> ShownCollection:
    """Return what the servers show for a collection named by *identity*.

    *policy* is the collection's own, with its rule's choices. *summary* is the
    one the server had, and *source_summary* its list's description, which
    stands in without one.

    Raises:
        InvalidFormatError: A template cannot be filled in.
    """
    title, group = identity.title, identity.collection_group
    filtering = policy.collection_filtering
    return ShownCollection(
        title=title,
        sort_title=format_sort_title(policy.sort_title_format, title=title, group=group)
        if policy.sort_title_format
        else None,
        summary=format_summary(
            policy.summary_format,
            title=title,
            group=group,
            start_date=policy.active_start_mmdd,
            end_date=policy.active_end_mmdd,
            summary=summary,
            source_summary=source_summary,
        )
        if policy.summary_format
        else summary or source_summary,
        order_type=policy.order_type,
        collection_mode=policy.collection_mode,
        # Plex filters every collection for its owner, so only a smart one says so.
        collection_filtering=filtering
        if kind is CollectionKind.SMART or filtering is not CollectionFiltering.ADMIN
        else None,
        visible_home=policy.visible_home,
        visible_shared=policy.visible_shared,
        visible_library=policy.visible_library,
    )


class CollectionDisplay:
    """Resolve a collection's display options and send them to its servers."""

    def __init__(self, *, access: CollectionAccess) -> None:
        self._access = access

    async def shown(
        self,
        row: MediaCollection,
        identity: CollectionIdentity,
        rule: CollectionRule | CollectionRuleWrite | None,
    ) -> ShownCollection:
        """Return what the servers show for *row* once it has *identity* and *rule*.

        Raises:
            InvalidFormatError: A template cannot be filled in.
        """
        async with self._access.database.read_session() as session:
            policy = await self._access.policy(
                session,
                await self._access.group(session, identity.collection_group),
                rule,
            )
        return shown_collection(
            identity,
            policy,
            kind=row.kind,
            summary=row.summary_source,
            source_summary=row.rule.source_summary if row.rule else None,
        )

    async def push(
        self, row: MediaCollection, shown: ShownCollection
    ) -> list[CopyChange]:
        """Send what is *shown* to every server copy of a managed collection.

        Each server keeps what it can: the order falls back to the default
        where it cannot keep it, and only Plex copies are smart. The title,
        sort title and summary are Overture's: each is written, and one without
        a value is handed back to the server. Returns the copies whose server
        refused them, which leaves the others to take theirs.
        """
        refused: list[CopyChange] = []
        for copy in self._access.servers.copies(row):
            if copy.server_item_id is None:
                continue
            provider = self._access.servers.provider(copy.server_id)
            smart = row.kind is CollectionKind.SMART and self._access.servers.plex(
                copy.lead.library_id
            )
            try:
                await self._access.servers.collections(copy.server_id).update_details(
                    copy.server_item_id,
                    copy.lead.library_id,
                    CollectionDetails(
                        title=shown.title,
                        summary=shown.summary or "",
                        sort_title=shown.sort_title or "",
                        mode=shown.collection_mode,
                        order=kept_order(
                            shown.order_type,
                            provider.server_type,
                            copy.lead.media_type,
                            smart=smart,
                        ),
                        smart=smart,
                        visible_home=shown.visible_home,
                        visible_shared=shown.visible_shared,
                        visible_library=shown.visible_library,
                        filtering=shown.collection_filtering,
                        empty=row.kind is CollectionKind.SEPARATOR,
                    ),
                )
            except MediaServerError as exc:
                refused.append(CopyChange.failed(copy, exc))
        return refused
