"""Artwork service operations."""

lazy from collections.abc import Sequence
lazy from dataclasses import dataclass, replace

lazy from sqlmodel.ext.asyncio.session import AsyncSession

lazy from overture.db.ledger import (
    ContentFacts,
    clear_selection,
    read_asset,
    record_content,
    record_file,
    select_art,
    select_upload,
)
lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.models.season import Season
lazy from overture.db.models.settings import get_app_settings
lazy from overture.db.session import Database
lazy from overture.db.stored import stored_id
lazy from overture.domain import ArtType, AssetScope, JobType, ServerAsset
lazy from overture.repositories.copies import CopyRepository
lazy from overture.repositories.seasons import SeasonRepository
lazy from overture.schemas.art import (
    ArtMatchResponse,
    ArtSourcesResponse,
    SaveArtRequest,
)
lazy from overture.schemas.common import SaveSelectionResponse, Status, StatusResponse
lazy from overture.schemas.library import ItemSelectionResponse, MediaItemRead
lazy from overture.schemas.removal import AssetRemoval, ItemArtAsset
lazy from overture.services.art.candidates import (
    ArtCandidates,
    CandidatePolicy,
    CandidateSources,
)
lazy from overture.services.art.choice import ArtSelection, ArtSelector
lazy from overture.services.art.collection_art import CollectionArtService
lazy from overture.services.art.matcher import ArtMatcher
lazy from overture.services.downloads.queue import DownloadQueue, JobTarget, QueuedJob
lazy from overture.services.items.completion import auto_unmonitor_completed
lazy from overture.services.items.library import (
    emit_library_item_upserted,
    require_item,
)
lazy from overture.services.local_assets.service import LocalAssets
lazy from overture.services.removal import ITEM_ART, AssetRemover
lazy from overture.services.storage.assets import AssetStorage
lazy from overture.services.storage.uploads import ArtUploads
lazy from overture.utils.errors import (
    InvalidRequestError,
    NotFoundError,
)
lazy from overture.utils.image_fetch import raise_if_rate_limited
lazy from overture.utils.time import utc_now
lazy from overture.ws.events import EventPublisher


@dataclass(frozen=True, slots=True)
class ArtChoice:
    """The artwork chosen for one slot of an item or of its season."""

    art_type: ArtType
    body: SaveArtRequest
    season_id: int | None = None


async def _require_art_target(
    db: AsyncSession,
    item: MediaItem,
    art_type: ArtType,
    season_id: int | None,
) -> MediaItem | Season:
    """Return the owner of the requested slot, refusing to guess at it.

    Raises:
        InvalidRequestError: When a season-owned slot names no reachable season.
    """
    target = await SeasonRepository(db).art_owner(item, art_type, season_id)
    if target is None:
        raise InvalidRequestError(
            f"{art_type.value} needs a season_id naming a season of this item"
        )
    return target


def _forget(target: MediaItem | Season, art_type: ArtType) -> None:
    """Forget an asset's selection and its content; a local file stays."""
    clear_selection(target, art_type.server_asset)


async def _art_owners(
    db: AsyncSession,
    item: MediaItem,
    art_types: Sequence[ArtType],
    season_id: int | None,
) -> list[tuple[ArtType, list[MediaItem | Season]]]:
    """Return who owns each slot: the item, its seasons, or the one season."""
    owners: list[tuple[ArtType, list[MediaItem | Season]]] = []
    for art_type in art_types:
        if not art_type.owned_by_season:
            owners.append((art_type, [item]))
        elif season_id is None:
            owners.append(
                (
                    art_type,
                    list(await SeasonRepository(db).list_for_item(stored_id(item))),
                )
            )
        else:
            owners.append(
                (art_type, [await _require_art_target(db, item, art_type, season_id)])
            )
    return owners


class ArtService:
    """Artwork of library items and their seasons.

    Collection artwork is :attr:`collections`; both validate choices through
    :attr:`selector`.
    """

    def __init__(
        self,
        *,
        database: Database,
        asset_storage: AssetStorage,
        matcher: ArtMatcher,
        downloads: DownloadQueue,
        publisher: EventPublisher,
        candidates: ArtCandidates,
        uploads: ArtUploads,
        selector: ArtSelector,
        collections: CollectionArtService,
        remover: AssetRemover,
        local_assets: LocalAssets,
    ) -> None:
        self._database = database
        self._remover = remover
        self._local_assets = local_assets
        self._asset_storage = asset_storage
        self._matcher = matcher
        self._downloads = downloads
        self._publisher = publisher
        self._candidates = candidates
        self.uploads = uploads
        self.selector = selector
        self.collections = collections

    async def _gather(
        self,
        item: MediaItem,
        art_type: ArtType,
        *,
        season_id: int | None,
        season_num: int | None,
        policy: CandidatePolicy,
    ) -> CandidateSources:
        """Return every source's options for one slot under *policy*."""
        return await self._candidates.gather(
            item,
            art_type,
            season_id=season_id,
            season_num=season_num,
            policy=policy,
            include_overturedb=True,
        )

    async def get_sources(
        self,
        item_id: int,
        art_type: ArtType,
        season_id: int | None = None,
        *,
        media_servers: bool = False,
    ) -> ArtSourcesResponse:
        """Fetch artwork options from TMDB, OvertureDB and the media servers.

        Args:
            item_id: The title whose slot is shown.
            art_type: The slot.
            season_id: The season, for a season's slot.
            media_servers: Ask the media servers even when the settings leave
                their art out, for a title TMDB offers too little for.
        """
        async with self._database.read_session() as db:
            item = await require_item(db, item_id)
            target = await SeasonRepository(db).art_owner(item, art_type, season_id)
            policy = CandidatePolicy.of(await get_app_settings(db))
            left_out = (
                policy.disable_media_server_art
                and not media_servers
                and bool(await CopyRepository(db).leads_first(item_id))
            )
        sources = await self._gather(
            item,
            art_type,
            season_id=season_id,
            season_num=target.season_num if isinstance(target, Season) else None,
            policy=replace(policy, disable_media_server_art=False)
            if media_servers
            else policy,
        )
        return ArtSourcesResponse(
            sources=sources.by_source,
            current_url=read_asset(target, art_type.server_asset).url
            if target
            else None,
            media_servers_left_out=left_out,
        )

    async def sources_for(
        self, item: MediaItem, art_type: ArtType, season_num: int | None
    ) -> ArtSourcesResponse:
        """Fetch artwork options for an unsaved item, which no server holds."""
        async with self._database.read_session() as db:
            policy = CandidatePolicy.of(await get_app_settings(db))
        sources = await self._gather(
            item, art_type, season_id=None, season_num=season_num, policy=policy
        )
        return ArtSourcesResponse(sources=sources.by_source)

    async def sources_for_collection(
        self, tmdb_id: int, art_type: ArtType
    ) -> ArtSourcesResponse:
        """Fetch artwork options for a catalog collection, which no server holds."""
        async with self._database.read_session() as db:
            policy = CandidatePolicy.of(await get_app_settings(db))
        sources = await self._candidates.gather_franchise(tmdb_id, art_type, policy)
        return ArtSourcesResponse(sources=sources.by_source)

    async def record_selection(
        self,
        db: AsyncSession,
        item: MediaItem,
        target: MediaItem | Season,
        art_type: ArtType,
        selection: ArtSelection,
    ) -> QueuedJob | None:
        """Record the choice; return its download job, if it needs one.

        The choice is saved before any download, so it survives a failed one
        and the next Assets run can restore it. An item without a local
        folder downloads nothing: the choice is all it records, and an
        uploaded image, kept in the image cache, is its file.

        Raises:
            OvertureError: When an item without a folder is given a
                media-server image, which only a download could record.
        """
        source = selection.source
        kind = art_type.server_asset
        upload = source if isinstance(source, ContentFacts) else None
        folder = item.folder_path is not None
        if upload is not None:
            select_upload(target, kind, upload.content_hash)
        elif selection.stored_url is not None:
            select_art(target, kind, selection.stored_url)
        elif not folder:
            raise InvalidRequestError(
                "Media server artwork needs an item with a local folder."
            )
        db.add(target)
        if not folder:
            if upload is not None:
                record_content(target, kind, upload)
            await auto_unmonitor_completed(db, item)
            return None
        return await self._downloads.queue_job(
            db,
            JobTarget.art(
                stored_id(item),
                art_type,
                source if isinstance(source, str) else None,
                upload_hash=upload.content_hash if upload is not None else None,
                season_id=target.id if target is not item else None,
            ),
        )

    async def save(
        self,
        item_id: int,
        art_type: ArtType,
        body: SaveArtRequest,
        season_id: int | None = None,
    ) -> ItemSelectionResponse:
        """Validate the chosen artwork, record it, and enqueue its download."""
        [queued], read = await self.save_each(
            item_id, [ArtChoice(art_type, body, season_id)]
        )
        return ItemSelectionResponse(
            selection=SaveSelectionResponse.of(queued), item=read
        )

    async def save_each(
        self, item_id: int, choices: Sequence[ArtChoice]
    ) -> tuple[list[QueuedJob | None], MediaItemRead]:
        """Save what is chosen for several slots of an item: all of it, or none.

        Returns:
            Each choice's download, if it needs one, and the updated item.
        """
        selections = [
            await self.selector.prepare(choice.art_type, choice.body)
            for choice in choices
        ]
        async with (
            self._asset_storage.asset_locks.acquire(item_id),
            self._database.write_session() as db,
        ):
            item = await require_item(db, item_id)
            queued = [
                await self.record_selection(
                    db,
                    item,
                    await _require_art_target(
                        db, item, choice.art_type, choice.season_id
                    ),
                    choice.art_type,
                    selection,
                )
                for choice, selection in zip(choices, selections, strict=True)
            ]

        await self._downloads.committed(db)
        read = await emit_library_item_upserted(
            item_id, "art.save", self._publisher, database=self._database
        )
        if read is None:
            raise NotFoundError("Item not found")
        return queued, read

    async def remove(
        self,
        item_id: int,
        asset: ItemArtAsset,
        removal: AssetRemoval,
        season_id: int | None = None,
    ) -> StatusResponse:
        """Forget an item's art, delete its local files or the server's copies.

        ``art`` names every slot of the item and its seasons, and a season
        poster without *season_id* every season's.
        """
        art_types = ITEM_ART[asset]
        deleted: set[tuple[ArtType, type[MediaItem | Season], int | None]] = set()
        async with self._asset_storage.asset_locks.acquire(item_id):
            async with self._database.read_session() as db:
                item = await require_item(db, item_id)
                owners = await _art_owners(db, item, art_types, season_id)
            # Overture's own files go first: a server deletes the file of an
            # image it keeps in a media folder as it deletes the image, which
            # one that may only read the folder cannot.
            try:
                for art_type, group in owners:
                    if removal.delete_file:
                        deleted.update(
                            (art_type, type(owner), owner.id)
                            for owner in await self._remover.delete_item_art_files(
                                item, group, art_type
                            )
                        )
                    if removal.delete_from_server:
                        await self._remover.delete_item_art_on_server(group, art_type)
            finally:
                # Jellyfin and Emby delete an image's file in the media folder
                # with it, even when they then fail.
                if removal.delete_from_server:
                    await self._local_assets.refresh(
                        item_id, kinds={kind.server_asset for kind in art_types}
                    )
            async with self._database.write_session() as db:
                item = await require_item(db, item_id)
                for art_type, group in await _art_owners(
                    db, item, art_types, season_id
                ):
                    for owner in group:
                        if removal.forget:
                            _forget(owner, art_type)
                        if (art_type, type(owner), owner.id) in deleted:
                            record_file(
                                owner, art_type.server_asset, None, at=utc_now()
                            )
                        db.add(owner)
                if removal.forget:
                    await self._downloads.cancel_assets(
                        db,
                        AssetScope(
                            item_id,
                            job_type=JobType.ART,
                            art_type=art_types[0] if len(art_types) == 1 else None,
                            season_id=season_id,
                        ),
                    )
            await self._downloads.committed(db)
            await self._remover.refresh_item(
                item, {ServerAsset(art_type) for art_type, _, _ in deleted}
            )
        await emit_library_item_upserted(
            item_id, "art.remove", self._publisher, database=self._database
        )
        return StatusResponse(status=Status.CLEARED)

    async def match(
        self,
        item_id: int,
        art_type: ArtType,
        threshold: int,
        season_id: int | None = None,
    ) -> ArtMatchResponse:
        """Run pHash matching for one slot and update match timestamps."""
        # Candidates come from several image hosts; while one is paused,
        # matching would wait it out or compare without its images.
        raise_if_rate_limited()
        async with self._database.read_session() as db:
            item = await require_item(db, item_id)
            await _require_art_target(db, item, art_type, season_id)

        outcome = await self._matcher.match_item_art(
            item_id=item_id,
            art_type=art_type,
            threshold=threshold,
            season_id=season_id,
            include_overturedb=True,
        )

        now = utc_now()
        async with self._database.write_session() as db:
            item = await require_item(db, item_id)
            target = await _require_art_target(db, item, art_type, season_id)
            item.last_matched_at = now
            db.add(item)
            if target is not item:
                target.last_matched_at = now
                db.add(target)

        await emit_library_item_upserted(
            item_id, "art.match", self._publisher, database=self._database
        )

        return outcome.response
