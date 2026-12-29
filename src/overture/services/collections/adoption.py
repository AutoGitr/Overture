"""Adopting unmanaged server collections and orphaning managed ones."""

lazy import urllib.parse

lazy from overture.collection_rules.formats import literal_template
lazy from overture.db.models.media_collection import MediaCollection
lazy from overture.domain import CollectionKind, CollectionOrder
lazy from overture.media_servers.plex.query import (
    decompile_plex_query,
    labelled_conditions,
    plex_field,
    plex_field_keys,
    plex_term_key,
)
lazy from overture.repositories.collection_items import CollectionItemRepository
lazy from overture.schemas.collections import (
    CollectionAdoptionRequest,
    CollectionDetail,
    CollectionLibraryCriteria,
    CollectionRuleWrite,
    CollectionWrite,
)
lazy from overture.services.collection_policy.destinations import place_collection
lazy from overture.services.collections.access import (
    MADE_BY_SET,
    SEPARATOR_KEPT,
    CollectionAccess,
)
lazy from overture.services.collections.display import displayed
lazy from overture.services.collections.editor import CollectionEditor
lazy from overture.services.collections.membership import Membership
lazy from overture.services.collections.reader import CollectionReader
lazy from overture.services.collections.rules import (
    criteria_of,
    member_criteria,
    shared_franchise,
)
lazy from overture.services.needs import apply_needs
lazy from overture.utils.errors import ConflictError


class CollectionAdoption:
    """Manage adoption of external server collections and orphaning of managed ones."""

    def __init__(
        self,
        *,
        access: CollectionAccess,
        membership: Membership,
        reader: CollectionReader,
        editor: CollectionEditor,
    ) -> None:
        self._access = access
        self._membership = membership
        self._reader = reader
        self._editor = editor

    async def _kept(self, collection_id: int) -> tuple[CollectionRuleWrite, int | None]:
        """The rule and TMDB collection that keep what a collection holds.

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
                ],
                # Members named one by one keep their order where a server can.
                order_type=CollectionOrder.CUSTOM
                if kept is None
                and any(member.tmdb_id is not None for member in members)
                and any(map(self._access.servers.plex, row.library_ids))
                else None,
            )
        )
        # The sort title and summary it has on the server stay its own.
        kept_rule = rule.model_copy(
            update={
                "sort_title_format": literal_template(row.sort_title)
                if row.sort_title is not None
                else None,
                "summary_format": literal_template(row.summary)
                if row.summary is not None
                else None,
            }
        )
        return kept_rule, row.tmdb_collection_id or franchise

    async def adopt(
        self, collection_id: int, body: CollectionAdoptionRequest
    ) -> CollectionDetail:
        """Give a collection made outside Overture the rule that keeps it as it is."""
        async with self._access.locked(collection_id):
            rule, tmdb_collection_id = await self._kept(collection_id)
            async with self._access.database.read_session() as session:
                row = await self._access.require(session, collection_id)
            await self._editor.save_locked(
                row,
                CollectionWrite(
                    title=row.title,
                    collection_group=body.group,
                    tmdb_collection_id=tmdb_collection_id,
                    rule=rule,
                ),
            )
        self._access.updated(collection_id, titles=True)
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
        self._access.changed()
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
                raise ConflictError(SEPARATOR_KEPT)
            if row.generated_value is not None and not set_removed:
                raise ConflictError(MADE_BY_SET)
            if rule.smart and any(
                labelled_conditions(criteria_of(part), part.media_type)
                for part in row.libraries
                if part.criteria is not None
                and self._access.servers.plex(part.library_id)
            ):
                raise ConflictError(
                    "Its Plex filter reads labels only Overture keeps; "
                    "make it a regular collection first",
                )
            # It shows what its server has now, which Overture's choices gave it.
            text = displayed(row, await self._access.policy(session, row.group, rule))
            row.summary, row.sort_title = text.summary, text.sort_title
            row.rule = None
            row.copies = [lead]
            row.kind = CollectionKind.SMART if lead.smart else CollectionKind.REGULAR
            for part in lead.libraries:
                part.criteria = None
            row.group = None
            row.leave_set()
            row.members_chosen_at = lead.members_sent_at = None
            lead.applied = lead.problem = None
            row.tmdb_collection_id = row.provider_tmdb_id
            place_collection(row, self._access.provider_registry)
            await apply_needs(session, collections=[row])
            session.add(row)

    async def _smart_adoption_rule(self, row: MediaCollection) -> CollectionRuleWrite:
        lead = self._access.servers.lead(row)
        if lead is None:
            raise ConflictError("The collection has no server copy")
        part = lead.lead
        media_type = part.media_type
        query = await self._access.servers.smart(part.library_id).filter_of(
            lead.held_id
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
