"""Reading collections as clients see them."""

lazy from collections.abc import Sequence

lazy from overture.catalog_contract.contract import entry_file_stem
lazy from overture.db.ledger import (
    Destination,
    combined_status,
    delivery,
    dimensions,
    read_asset,
)
lazy from overture.db.models.catalog import CatalogCollection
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
lazy from overture.integrations.proxy import ProxyClientManager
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
lazy from overture.services.collection_policy.effective import (
    CollectionPolicy,
    resolve_policy,
)
lazy from overture.services.collections.access import (
    CollectionAccess,
    catalog_collections,
)
lazy from overture.services.collections.membership import display_order
lazy from overture.services.collections.rules import criteria_of, rule_read
lazy from overture.services.downloads.collection_theme import (
    collection_theme_unavailable,
)
lazy from overture.services.records import database_record
lazy from overture.services.served import ServedBytes
lazy from overture.services.servers.images import proxy_provider_image
lazy from overture.utils.errors import NotFoundError
lazy from overture.utils.image import has_incorrect_aspect_ratio


def _server_image_version(
    row: MediaCollection, kind: ServerAsset, lead: CollectionLibrary | None
) -> str | None:
    """Name the lead copy's current image without revealing its URL."""
    found = (
        delivery(
            read_asset(row, kind),
            Destination(lead.server_id, lead.server_item_id),
        )
        if lead
        else None
    )
    return image_version(found.observed_ref if found else None)


def collection_metadata_issues(row: MediaCollection) -> list[MetadataIssue]:
    """The gaps in a collection's metadata: a TMDB collection and a server copy."""
    found = {
        MetadataIssue.NO_TMDB_ID: row.tmdb_collection_id is None,
        MetadataIssue.NO_SERVER_ID: not row.copies,
    }
    return [issue for issue in MetadataIssue if found.get(issue)]


def collection_read(
    row: MediaCollection,
    catalog: CatalogCollection | None,
    policy: CollectionPolicy,
    *,
    copies: Sequence[CollectionLibrary],
    settings: AppSettings,
) -> CollectionRead:
    """Map a stored collection, its catalog entry and its policy to public output.

    The collection holds what its servers show; its rule holds the choices
    Overture keeps it by, which an unmanaged collection has none of. *copies*
    holds a part for each server copy on the configured servers, the lead first.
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
        sort_title_format=rule.sort_title_format if rule else None,
        summary_format=rule.summary_format if rule else None,
        collection_group=row.group_name,
        collection_mode=row.collection_mode,
        order_type=row.order_type,
        collection_filtering=row.collection_filtering,
        visible_home=row.visible_home,
        visible_shared=row.visible_shared,
        visible_library=row.visible_library,
        active_start_mmdd=rule.active_start_mmdd if rule else None,
        active_end_mmdd=rule.active_end_mmdd if rule else None,
        delete_when_inactive=rule.delete_when_inactive if rule else None,
        withheld=not copies,
        metadata_issues=collection_metadata_issues(row),
        unsynced=row.unsynced,
        managed=rule is not None,
        sync_failed=bool(rule and rule.last_error),
        last_rule_sync=rule.last_synced_at if rule else None,
        generated_value=row.generated_value,
        server_poster_version=_server_image_version(row, ServerAsset.POSTER, lead),
        server_background_version=_server_image_version(
            row, ServerAsset.BACKGROUND, lead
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
        catalog_complete=bool(
            catalog
            and (
                catalog.youtube_id_overturedb
                or (settings.overturedb_no_theme and catalog.no_theme)
            )
        ),
        catalog_themerrdb=bool(catalog and catalog.youtube_id_themerrdb),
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

    def __init__(
        self, *, access: CollectionAccess, proxy_clients: ProxyClientManager
    ) -> None:
        self._access = access
        self._proxy_clients = proxy_clients

    @property
    def supported(self) -> bool:
        """Whether any configured server has collections at all."""
        return self._access.servers.supported

    async def listed(self) -> list[CollectionRead]:
        """Return the collections the last sync listed.

        Separators are left out: each is part of its group, which keeps it.
        """
        self._access.servers.require_collections()
        async with self._access.database.read_session() as session:
            repo = CollectionRepository(session)
            rows = [
                row
                for row in await repo.list_listed()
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
        return database_record(stored, read, libraries=libraries, servers=servers)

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
            rule=rule_read(row.rule, row) if row.rule else None,
            theme_unavailable=reason,
            theme_writable=reason is None,
            catalog_entry_key=entry_file_stem({"tmdb_id": entry.tmdb_id})
            if entry
            else None,
            catalog_title=entry.title if entry else None,
            youtube_id_overturedb=entry.youtube_id_overturedb if entry else None,
            youtube_id_themerrdb=entry.youtube_id_themerrdb if entry else None,
        )

    async def inherited_policy(self, name: str | None = None) -> CollectionDefaults:
        """Expose resolved defaults for form placeholders without duplicating rules."""
        async with self._access.database.read_session() as session:
            policy = await self._access.policy(
                session, await self._access.group(session, name)
            )
        return CollectionDefaults.model_validate(
            {key: getattr(policy, key) for key in CollectionDefaults.model_fields}
        )

    async def image(
        self, collection_id: int, art_type: ArtType, size: ImageSize | None
    ) -> ServedBytes:
        """Proxy the lead copy's poster or background with bounded response size."""
        self._access.servers.require_collections()
        if art_type.owned_by_season:
            raise NotFoundError("Collection image not found")
        async with self._access.database.read_session() as session:
            row = await CollectionRepository(session).get(collection_id)
        lead = self._access.servers.lead(row) if row is not None else None
        if row is None or row.last_synced_at is None or lead is None:
            raise NotFoundError("Collection not found")
        seen = delivery(
            read_asset(row, art_type.server_asset),
            Destination(lead.server_id, lead.server_item_id),
        )
        if seen is None or (current_url := seen.observed_ref) is None:
            raise NotFoundError("Collection image not found")
        request = await self._access.servers.provider(
            lead.server_id
        ).build_collection_image_request(
            lead.copy_id, art_type, size, current_url=current_url
        )
        return await proxy_provider_image(request, proxy_clients=self._proxy_clients)
