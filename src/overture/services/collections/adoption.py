"""Adopting unmanaged server collections and orphaning managed ones."""

lazy import urllib.parse
lazy from collections.abc import Awaitable, Callable

lazy from overture.collection_rules.formats import literal_template
lazy from overture.db.models.media_collection import MediaCollection
lazy from overture.domain import CollectionKind
lazy from overture.media_servers.plex.query import (
    decompile_plex_query,
    plex_field,
    plex_field_keys,
    plex_term_key,
)
lazy from overture.repositories.collection_items import CollectionItemRepository
lazy from overture.repositories.collections import CollectionRepository
lazy from overture.schemas.collections import (
    CollectionAdoptionPlan,
    CollectionAdoptionRequest,
    CollectionDetail,
    CollectionLibraryCriteria,
    CollectionRuleRead,
    CollectionRuleWrite,
)
lazy from overture.services.collection_policy.destinations import place_collection
lazy from overture.services.collections.access import CollectionAccess
lazy from overture.services.collections.membership import Membership
lazy from overture.services.collections.reader import CollectionReader
lazy from overture.services.collections.rules import (
    criteria_of,
    member_criteria,
    shared_franchise,
)
lazy from overture.services.needs import apply_needs
lazy from overture.utils.errors import ConflictError
lazy from overture.utils.time import utc_now

type SaveRuleCallback = Callable[
    [MediaCollection, CollectionRuleWrite], Awaitable[CollectionRuleRead]
]


class CollectionAdoption:
    """Manage adoption of external server collections and orphaning of managed ones."""

    def __init__(
        self,
        *,
        access: CollectionAccess,
        membership: Membership,
        reader: CollectionReader,
        save_rule: SaveRuleCallback,
    ) -> None:
        self._access = access
        self._membership = membership
        self._reader = reader
        self._save_rule = save_rule

    async def adoption_plan(self, collection_id: int) -> CollectionAdoptionPlan:
        """What adopting a collection made outside Overture would keep.

        A regular collection keeps its current members; a Plex smart collection
        keeps its filter, read back into criteria. Movies that all belong to one
        TMDB collection keep it as their source, and it gives them art and a theme.

        Raises:
            ConflictError: When it already has a rule.
            InvalidRequestError: When its Plex filter has terms criteria cannot express.
        """
        async with self._access.database.read_session() as session:
            row = await self._access.require(session, collection_id)
            if row.rule is not None:
                raise ConflictError("Overture already manages it")
            members = await CollectionItemRepository(session).members(collection_id)
        franchise = shared_franchise(members)
        # Only TMDB can list a franchise's parts on each sync.
        kept = franchise if self._access.app_config.tmdb_configured else None
        rule = (
            await self._smart_adoption_rule(row)
            if row.kind is CollectionKind.SMART
            else CollectionRuleWrite(
                libraries=[
                    CollectionLibraryCriteria(
                        library_id=part.library_id,
                        criteria=member_criteria(
                            row,
                            [m for m in members if m.library_id == part.library_id],
                            franchise=kept,
                        ),
                    )
                    for part in row.libraries
                ]
            )
        )
        return CollectionAdoptionPlan(
            # The sort title and summary it has on the server stay its own.
            rule=rule.model_copy(
                update={
                    "sort_title_format": literal_template(row.sort_title)
                    if row.sort_title is not None
                    else None,
                    "summary_format": literal_template(row.summary)
                    if row.summary is not None
                    else None,
                }
            ),
            tmdb_collection_id=row.tmdb_collection_id or franchise,
        )

    async def adopt(
        self, collection_id: int, body: CollectionAdoptionRequest
    ) -> CollectionDetail:
        """Give a collection made outside Overture the rule its plan keeps."""
        plan = await self.adoption_plan(collection_id)
        group = body.group
        async with self._access.locked(collection_id):
            async with self._access.database.write_session() as session:
                stored = await self._access.require(session, collection_id)
                stored.group = await CollectionRepository(session).ensure_group(group)
                stored.tmdb_collection_id = plan.tmdb_collection_id
                session.add(stored)
            await self._save_rule(stored, plan.rule)
        return await self._reader.get(collection_id)

    async def orphan(self, collection_id: int) -> CollectionDetail:
        """Stop managing a collection; the server keeps it, listed as unmanaged.

        The reverse of adoption: the rule and group go, and the collection is
        listed under Unmanaged until it is adopted again. Plex holds a
        cross-library collection as one collection per library, and each server
        its own, which are unrelated once Overture stops managing them, so this
        row keeps the lead copy and the next library sync lists the rest on
        their own.

        Raises:
            ConflictError: When it has no server copy to keep, it is its
                group's separator, its group's set made it, or its Plex
                filter reads Overture's labels.
        """
        async with self._access.locked(collection_id):
            await self.orphan_locked(collection_id)
        await self._access.changed()
        return await self._reader.get(collection_id)

    async def orphan_locked(
        self, collection_id: int, *, set_removed: bool = False
    ) -> None:
        """Orphan a collection whose locks the caller holds.

        *set_removed* is for a group deleted with its set, so nothing
        recreates what the set made.
        """
        async with self._access.database.write_session() as session:
            row = await self._access.require(session, collection_id)
            rule = row.rule
            if rule is None:
                raise ConflictError("Overture does not manage it")
            lead = self._access.servers.lead(row)
            if lead is None:
                raise ConflictError("It is not on the media server; delete it instead")
            if row.kind is CollectionKind.SEPARATOR:
                raise ConflictError(
                    "Its group keeps the separator; change the group instead"
                )
            if row.generated_value is not None and not set_removed:
                raise ConflictError(
                    "Its group's set made it; remove its value from the set"
                )
            if rule.smart and any(
                self._membership.labels(
                    part.library_id, part.media_type, criteria_of(part)
                )
                for part in row.libraries
                if part.criteria is not None
            ):
                raise ConflictError(
                    "Its Plex filter reads labels only Overture keeps; "
                    "make it a regular collection first",
                )
            row.rule = None
            row.libraries = [
                p
                for p in row.libraries
                if (p.server_id, p.server_item_id)
                == (lead.server_id, lead.server_item_id)
            ]
            for part in row.libraries:
                part.criteria = None
                session.add(part)
            row.group = None
            row.leave_set()
            row.unsynced = row.unsynced_members = False
            row.tmdb_collection_id = row.provider_tmdb_id
            row.updated_at = utc_now()
            place_collection(row, self._access.provider_registry)
            await apply_needs(session, collections=[row])
            session.add(row)

    async def _smart_adoption_rule(self, row: MediaCollection) -> CollectionRuleWrite:
        part = self._access.servers.lead(row)
        if part is None or part.server_item_id is None:
            raise ConflictError("The collection has no server copy")
        media_type = part.media_type
        query = await self._access.servers.smart(part.library_id).filter_of(
            part.server_item_id
        )
        fields = plex_field_keys(media_type)
        names: dict[str, dict[str, str]] = {}
        for name, _ in urllib.parse.parse_qsl(query):
            key = plex_term_key(name, media_type)
            field = fields.get(key)
            if field is None or key in names or plex_field(field).type != "tag":
                continue
            choices = await self._access.libraries.filter_choices(
                part.library_id, media_type, key
            )
            names[key] = dict(choices)
        decompiled = decompile_plex_query(query, media_type=media_type, names=names)
        return CollectionRuleWrite(
            libraries=[
                CollectionLibraryCriteria(
                    library_id=part.library_id, criteria=decompiled.criteria
                )
            ],
            smart=True,
            order_type=decompiled.order,
            limit=decompiled.limit,
        )
