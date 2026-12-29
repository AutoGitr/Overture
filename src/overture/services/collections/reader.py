"""Reading collections as clients see them."""

lazy from collections.abc import Sequence

lazy from overture.catalog_contract.contract import Entry, entry_file_stem
lazy from overture.db.ledger import (
    Destination,
    combined_status,
    delivery,
    dimensions,
    read_asset,
)
lazy from overture.db.models.media_collection import CollectionLibrary, MediaCollection
lazy from overture.db.models.settings import AppSettings, get_app_settings
lazy from overture.db.stored import stored_id
lazy from overture.domain import (
    ITEM_ART_TYPES,
    ArtType,
    CollectionKind,
    ImageSize,
    MetadataIssue,
    ServerAsset,
)
lazy from overture.media_servers.adapters import image_version
lazy from overture.repositories.collection_items import CollectionItemRepository
lazy from overture.repositories.collections import CollectionRepository
lazy from overture.repositories.records import RecordRepository
lazy from overture.schemas.collections import (
    CollectionCopyRead,
    CollectionDefaults,
    CollectionDetail,
    CollectionRead,
)
lazy from overture.schemas.records import DatabaseRecord
lazy from overture.services.asset_reads import assets_read
lazy from overture.services.catalog.agreement import collection_agreement
lazy from overture.services.catalog.entries import (
    settles_theme,
)
lazy from overture.services.collection_policy.effective import (
    CollectionPolicy,
    resolve_policy,
)
lazy from overture.services.collection_policy.themes import (
    collection_theme_unavailable,
)
lazy from overture.services.collections.access import (
    CollectionAccess,
    catalog_collections,
)
lazy from overture.services.collections.membership import display_order
lazy from overture.services.collections.rules import criteria_of, rule_read
lazy from overture.services.records import database_record
lazy from overture.services.served import ServedBytes
lazy from overture.services.servers.images import RemoteImages
lazy from overture.utils.errors import NotFoundError
lazy from overture.utils.image import has_incorrect_aspect_ratio


def _server_image(
    row: MediaCollection, kind: ServerAsset, lead: CollectionLibrary | None
) -> str | None:
    """The server's own reference to the image the lead copy shows."""
    if lead is None:
        return None
    seen = delivery(
        read_asset(row, kind), Destination(lead.server_id, lead.server_item_id)
    )
    return seen.observed_ref if seen else None


def collection_metadata_issues(row: MediaCollection) -> list[MetadataIssue]:
    """The gaps in a collection's metadata: a TMDB collection and a server copy."""
    found = {
        MetadataIssue.NO_TMDB_ID: row.tmdb_collection_id is None,
        MetadataIssue.NO_SERVER_ID: not row.copies,
    }
    return [issue for issue in MetadataIssue if found.get(issue)]


def collection_read(
    row: MediaCollection,
    catalog: Entry | None,
    policy: CollectionPolicy,
    *,
    copies: Sequence[CollectionLibrary],
    settings: AppSettings,
) -> CollectionRead:
    """Map a stored collection, its catalog entry and its policy to public output.

    *copies* holds a part for each server copy on the configured servers, the lead
    first.
    """
    lead = copies[0] if copies else None
    rule = row.rule
    return CollectionRead(
        id=stored_id(row),
        assets=assets_read(row),
        art_status=combined_status(
            read_asset(row, kind).status
            for kind in (ServerAsset.POSTER, ServerAsset.BACKGROUND)
        ),
        kind=row.kind,
        title=row.title,
        summary=row.summary,
        sort_title=row.sort_title,
        collection_group=row.group_name,
        order_type=row.order_type,
        withheld=not copies,
        metadata_issues=collection_metadata_issues(row),
        unsynced=row.unsynced,
        managed=rule is not None,
        sync_failed=bool(rule and rule.last_error),
        last_rule_sync=rule.last_synced_at if rule else None,
        generated_value=row.generated_value,
        server_poster_version=image_version(
            _server_image(row, ServerAsset.POSTER, lead)
        ),
        server_background_version=image_version(
            _server_image(row, ServerAsset.BACKGROUND, lead)
        ),
        child_count=row.child_count,
        below_minimum=row.child_count < policy.minimum_items,
        media_types=row.media_types,
        library_ids=row.library_ids,
        server_added_at=row.server_added_at,
        copies=[
            CollectionCopyRead(
                server_id=copy.server_id,
                server_item_id=copy.copy_id,
                library_ids=[
                    part.library_id
                    for part in row.libraries
                    if (part.server_id, part.server_item_id)
                    == (copy.server_id, copy.server_item_id)
                ],
            )
            for copy in copies
        ],
        monitored=row.monitored,
        tmdb_collection_id=row.tmdb_collection_id,
        catalog_complete=catalog is not None and settles_theme(catalog, settings),
        catalog_themerrdb=bool(catalog and catalog["youtube_id_themerrdb"]),
        catalog_selections=collection_agreement(
            row, catalog, policy.overturedb_posters
        ),
        has_incorrect_aspect_ratio=any(
            has_incorrect_aspect_ratio(
                *dimensions(read_asset(row, art_type.server_asset)),
                art_type,
                settings.aspect_ratio_tolerance,
            )
            for art_type in ITEM_ART_TYPES
        ),
        contributed_style=policy.contributed_style,
        home_order=policy.home_order,
    )


class CollectionReader:
    """List collections and show one, with their catalog entries and policy."""

    def __init__(self, *, access: CollectionAccess, images: RemoteImages) -> None:
        self._access = access
        self._images = images

    @property
    def supported(self) -> bool:
        """Whether any configured server has collections at all."""
        return self._access.provider_registry.configured

    async def listed(self) -> list[CollectionRead]:
        """Return every collection.

        Separators are left out: each is part of its group, which keeps it.
        """
        self._access.provider_registry.require_configured()
        async with self._access.database.read_session() as session:
            repo = CollectionRepository(session)
            rows = [
                row
                for row in await repo.list_all()
                if row.kind is not CollectionKind.SEPARATOR
            ]
            settings = await get_app_settings(session)
            catalog = await catalog_collections(
                session,
                {row.tmdb_collection_id for row in rows if row.tmdb_collection_id},
            )
        return [
            collection_read(
                row,
                catalog.get(row.tmdb_collection_id or 0),
                resolve_policy(settings, row.group, row.rule),
                copies=self._access.servers.held_copies(row),
                settings=settings,
            )
            for row in rows
        ]

    async def record(self, collection_id: int) -> DatabaseRecord:
        """Return a collection's stored rows and what the API derives from them."""
        read = await self.get(collection_id)
        async with self._access.database.read_session() as session:
            records = RecordRepository(session)
            stored = await records.rows(MediaCollection, collection_id)
            libraries = await records.library_names(stored)
            servers = await records.server_names(stored)
            tmdb_id = read.tmdb_collection_id or 0
            catalog = await catalog_collections(session, {tmdb_id})
        return database_record(
            stored,
            read,
            libraries=libraries,
            servers=servers,
            catalog=catalog.get(tmdb_id),
        )

    async def get(self, collection_id: int) -> CollectionDetail:
        """Return one collection with its members and catalog entry.

        Raises:
            NotFoundError: For a separator, which only its group shows.
        """
        async with self._access.database.read_session() as session:
            row = await self._access.require(session, collection_id)
            if row.kind is CollectionKind.SEPARATOR:
                raise NotFoundError("Collection not found")
            members = display_order(
                list(
                    {
                        member.id: member
                        for member in await CollectionItemRepository(session).members(
                            stored_id(row)
                        )
                    }.values()
                ),
                row.order_type,
            )
            settings = await get_app_settings(session)
            policy = resolve_policy(settings, row.group, row.rule)
            catalog = await catalog_collections(
                session,
                {row.tmdb_collection_id} if row.tmdb_collection_id else set(),
            )
        entry = catalog.get(row.tmdb_collection_id or 0)
        reason = await collection_theme_unavailable(
            row, provider_registry=self._access.provider_registry
        )
        return CollectionDetail(
            **collection_read(
                row,
                entry,
                policy,
                copies=self._access.servers.held_copies(row),
                settings=settings,
            ).model_dump(),
            effective_sync_mode=policy.sync_mode,
            lists_missing=any(
                criteria_of(part).listing_sources()
                for part in row.libraries
                if part.criteria is not None
            ),
            member_ids=[member.id for member in members],
            rule=rule_read(row) if row.rule else None,
            theme_unavailable=reason,
            catalog_entry_key=entry_file_stem(entry) if entry else None,
            youtube_id_overturedb=entry["youtube_id_overturedb"] if entry else None,
            youtube_id_themerrdb=entry["youtube_id_themerrdb"] if entry else None,
        )

    async def inherited_policy(self, name: str | None = None) -> CollectionDefaults:
        """Expose resolved defaults for form placeholders without duplicating rules."""
        async with self._access.database.read_session() as session:
            policy = await self._access.policy(
                session, await CollectionRepository(session).group(name)
            )
        return CollectionDefaults.model_validate(policy, from_attributes=True)

    async def image(
        self, collection_id: int, art_type: ArtType, size: ImageSize | None
    ) -> ServedBytes:
        """Proxy the lead copy's poster or background with bounded response size."""
        if art_type.owned_by_season:
            raise NotFoundError("Collection image not found")
        async with self._access.database.read_session() as session:
            row = await self._access.require(session, collection_id)
        lead = self._access.servers.lead(row)
        current_url = _server_image(row, art_type.server_asset, lead)
        if lead is None or current_url is None:
            raise NotFoundError("Collection image not found")
        provider = self._access.provider_registry.get(lead.server_id)
        return await self._images.proxy(
            await provider.collection_image_url(
                lead.copy_id, art_type, size, current_url=current_url
            )
        )
