"""Artwork of media-server collections: candidates, uploads and matching."""

lazy from collections.abc import AsyncGenerator, Mapping
lazy from contextlib import asynccontextmanager
lazy from functools import partial

lazy from sqlmodel.ext.asyncio.session import AsyncSession

lazy from overture.db.ledger import (
    Destination,
    Evidence,
    Selection,
    clear_selection,
    confirm_delivery,
    content,
    delivery,
    observe,
    read_asset,
    record_content,
    select_art,
    select_upload,
    selection,
)
lazy from overture.db.ledger import generation as ledger_generation
lazy from overture.db.models.media_collection import MediaCollection
lazy from overture.db.models.settings import get_app_settings
lazy from overture.db.session import Database
lazy from overture.domain import (
    ITEM_ART_TYPES,
    UNMANAGED_REFUSAL,
    ArtGeneration,
    ArtSource,
    ArtStyle,
    ArtType,
    CollectionKind,
    CollectionPosterStyle,
    ImageSize,
)
lazy from overture.media_servers.registry import ProviderRegistry
lazy from overture.repositories.collection_items import CollectionItemRepository
lazy from overture.repositories.collections import CollectionRepository
lazy from overture.schemas.art import (
    ArtCandidate,
    ArtSourcesResponse,
    SaveCollectionArtRequest,
)
lazy from overture.schemas.common import Status, StatusResponse
lazy from overture.schemas.removal import AssetRemoval
lazy from overture.services.art.candidates import (
    MEMBER_BACKGROUNDS,
    MEMBER_BACKGROUNDS_TOTAL,
    ArtCandidates,
    CandidatePolicy,
    CandidateSources,
    in_source_order,
)
lazy from overture.services.art.choice import ArtSelector
lazy from overture.services.art.match import ArtMatch, ArtReference
lazy from overture.services.art.matcher import ArtMatcher
lazy from overture.services.collection_policy.copies import held_copies
lazy from overture.services.collection_policy.delivery import CollectionDelivery
lazy from overture.services.collection_policy.destinations import (
    collection_destinations,
)
lazy from overture.services.collection_policy.locks import (
    COLLECTIONS_LOCK,
    collection_lock,
)
lazy from overture.services.downloads.queue import DownloadQueue
lazy from overture.services.image_workers import ImageWorkers
lazy from overture.services.removal import NO_COLLECTION_ART_FILE, AssetRemover
lazy from overture.services.served import ServedFile
lazy from overture.services.servers.copies import ServerCopies
lazy from overture.services.storage.content import Chosen, Content
lazy from overture.services.storage.image_cache import CachedOriginal, ImageCache
lazy from overture.services.storage.served_images import cached_image
lazy from overture.utils.art_urls import PublicArtUrl
lazy from overture.utils.errors import (
    ConflictError,
    InvalidRequestError,
    NotFoundError,
)
lazy from overture.utils.locks import KeyedLock
lazy from overture.utils.time import utc_now
lazy from overture.ws.events import EventPublisher


def chosen_poster_style(
    art_type: ArtType, candidate: ArtCandidate
) -> CollectionPosterStyle | None:
    """The poster style an automatic choice of *candidate* is saved with.

    A link OvertureDB holds keeps its style there; any other poster is an
    individual one.
    """
    if art_type is not ArtType.POSTER:
        return None
    return candidate.poster_style or CollectionPosterStyle.INDIVIDUAL


def _headed(row: MediaCollection) -> bool:
    """Whether a poster can show the collection's group above its title.

    A separator's title is its group, so it has no heading.
    """
    return row.kind is not CollectionKind.SEPARATOR and bool(row.group_name)


class CollectionArtService:
    """Offer, upload, adopt, clear and match the artwork of collections."""

    def __init__(
        self,
        *,
        database: Database,
        asset_locks: KeyedLock[int | str],
        matcher: ArtMatcher,
        image_workers: ImageWorkers,
        publisher: EventPublisher,
        provider_registry: ProviderRegistry,
        candidates: ArtCandidates,
        image_cache: ImageCache,
        selector: ArtSelector,
        remover: AssetRemover,
        server_copies: ServerCopies,
        delivery: CollectionDelivery,
        downloads: DownloadQueue,
    ) -> None:
        self._remover = remover
        self._downloads = downloads
        self._server_copies = server_copies
        self._delivery = delivery
        self._database = database
        self._asset_locks = asset_locks
        self._matcher = matcher
        self._image_workers = image_workers
        self._publisher = publisher
        self._provider_registry = provider_registry
        self._candidates = candidates
        self._image_cache = image_cache
        self._selector = selector

    async def found(self, collection_id: int, art_type: ArtType) -> CandidateSources:
        """Return the collection art its sources have, best first."""
        async with self._database.read_session() as db:
            row = await _require(db, collection_id, art_type)
            policy = CandidatePolicy.of(await get_app_settings(db))
        return await self._candidates.gather_collection(row, art_type, policy)

    async def sources(
        self, collection_id: int, art_type: ArtType
    ) -> ArtSourcesResponse:
        """Offer what sources have, and art generated in each style.

        Posters are generated with the title, under the group when there is one
        and alone; backgrounds without text.
        """
        async with self._database.read_session() as db:
            row = await _require(db, collection_id, art_type)
            policy = CandidatePolicy.of(await get_app_settings(db))
            members = (
                await CollectionItemRepository(db).member_tmdb_titles(
                    collection_id, MEMBER_BACKGROUNDS_TOTAL
                )
                if art_type is ArtType.BACKGROUND
                else []
            )
        found = await self._candidates.gather_collection(row, art_type, policy)
        # Only the picker offers them: matching a run's collections would
        # fingerprint a hundred more images each.
        from_members = (
            {
                MEMBER_BACKGROUNDS: await self._candidates.member_backgrounds(
                    row.title, members, policy
                )
            }
            if members
            else {}
        )
        variants = (
            (False, True)
            if art_type is ArtType.POSTER and _headed(row)
            else (art_type is ArtType.POSTER,)
        )
        generated = [
            ArtCandidate(
                url=f"/api/collections/{collection_id}/art/{art_type}/generated/{style}"
                + ("?title_only=true" if title_only else ""),
                source=ArtSource.GENERATED,
                art_type=art_type,
                generated=style,
                title_only=title_only,
            )
            for title_only in variants
            for style in ArtStyle
        ]
        return ArtSourcesResponse(
            sources=in_source_order(
                {
                    **found.by_source,
                    **from_members,
                    ArtSource.GENERATED: generated,
                }
            ),
            current_url=read_asset(row, art_type.server_asset).url,
        )

    async def preview(
        self, collection_id: int, art_type: ArtType, generation: ArtGeneration
    ) -> bytes:
        """Return the PNG choosing *generation* would generate for the collection."""
        async with self._database.read_session() as db:
            row = await _require(db, collection_id, art_type)
        return await self._render(row, art_type, generation)

    async def save(
        self,
        collection_id: int,
        art_type: ArtType,
        body: SaveCollectionArtRequest,
        *,
        wait: bool = False,
    ) -> StatusResponse:
        """Send a choice to the collection's server copies, and record it.

        A background run waits out a host's rate limits with *wait*.

        Raises:
            UnavailableError: While the link's host is paused, without *wait*.
        """
        chosen = await self.fetch(collection_id, art_type, body, wait=wait)
        await self._send(collection_id, art_type, chosen)
        return StatusResponse(status=Status.OK)

    async def fetch(
        self,
        collection_id: int,
        art_type: ArtType,
        body: SaveCollectionArtRequest,
        *,
        wait: bool,
    ) -> Chosen:
        """Fetch or generate a choice, for the collection's server copies.

        Art to generate is generated from the collection's title and group, kept
        in the image cache, and recorded as generated so a new title, or a
        cache that lost it, generates it again.

        Raises:
            InvalidRequestError: When a poster link has no poster style, or
                a background has one.
            UnavailableError: While the link's host is paused, without *wait*.
        """
        if (body.poster_style is None) is (
            art_type is ArtType.POSTER and body.url is not None
        ):
            raise InvalidRequestError(
                "A collection's poster link, and only that, has a poster style"
            )
        generation = body.generation
        if (
            generation is not None
            and generation.title_only
            and art_type is not ArtType.POSTER
        ):
            raise InvalidRequestError("Only posters are generated with a title")
        async with self._database.read_session() as db:
            row = await _require(db, collection_id, art_type, managed=True)
        if generation is not None:
            return await self._generate(row, art_type, generation)
        return await self._chosen(art_type, body, wait=wait)

    async def _send(
        self, collection_id: int, art_type: ArtType, chosen: Chosen
    ) -> None:
        """Send *chosen* to every server copy, and record it."""
        async with self._sending(collection_id):
            await self._delivery.send(collection_id, art_type.server_asset, chosen)

    @asynccontextmanager
    async def _sending(self, collection_id: int) -> AsyncGenerator[None]:
        """Hold the locks that changing a collection's art on its servers takes."""
        async with (
            self._asset_locks.acquire(COLLECTIONS_LOCK),
            self._asset_locks.acquire(collection_lock(collection_id)),
        ):
            yield

    async def _render(
        self, row: MediaCollection, art_type: ArtType, generation: ArtGeneration
    ) -> bytes:
        """Render a collection's art as :class:`ArtGeneration` describes it."""
        workers = self._image_workers
        if art_type is ArtType.BACKGROUND:
            return await workers.render_art(art_type, generation.style)
        heading = row.group_name if _headed(row) and not generation.title_only else None
        return await workers.render_art(art_type, generation.style, row.title, heading)

    async def _generate(
        self, row: MediaCollection, art_type: ArtType, generation: ArtGeneration
    ) -> Chosen:
        """Generate the collection's art as *generation* says, into the cache."""
        content = await self._image_cache.keep(
            await self._render(row, art_type, generation)
        )
        return Chosen(
            content,
            partial(
                select_upload,
                kind=art_type.server_asset,
                upload_hash=content.facts.content_hash,
                generated=generation,
            ),
        )

    async def _chosen(
        self, art_type: ArtType, body: SaveCollectionArtRequest, *, wait: bool
    ) -> Chosen:
        """Fetch the link or upload *body* chooses."""
        selection = await self._selector.select(art_type, body)
        kind = art_type.server_asset
        if isinstance(selection.source, Content):
            upload = selection.source
            return Chosen(
                upload,
                partial(
                    select_upload, kind=kind, upload_hash=upload.facts.content_hash
                ),
            )
        content = await self._selector.fetch(art_type, selection.source, wait=wait)
        if selection.stored_url is None:
            # A media-server image has no link, and a stored one names other art.
            return Chosen(content, partial(clear_selection, kind=kind))
        return Chosen(
            content,
            partial(
                select_art,
                kind=kind,
                url=selection.stored_url,
                poster_style=body.poster_style,
            ),
        )

    async def regenerate(
        self, collection_id: int, art_type: ArtType, *, resend: bool
    ) -> None:
        """Generate art again if what it shows changed, or *resend* it."""
        async with self._database.read_session() as db:
            row = await _require(db, collection_id, art_type, managed=True)
        await self._redraw(collection_id, row, art_type, resend=resend)

    async def _redraw(
        self,
        collection_id: int,
        row: MediaCollection,
        art_type: ArtType,
        *,
        resend: bool,
    ) -> bool:
        """Generate the slot's art again, and send it if it changed or *resend*.

        Returns:
            Whether the slot holds generated art.
        """
        asset = read_asset(row, art_type.server_asset)
        generation = ledger_generation(asset)
        if generation is None:
            return False
        generated = await self._generate(row, art_type, generation)
        if resend or generated.content.facts.content_hash != asset.upload_hash:
            await self._send(collection_id, art_type, generated)
        return True

    async def reupload(self, collection_id: int, art_type: ArtType) -> None:
        """Send every server copy the asset's content again, and record it delivered.

        The content is the art the asset generates, drawn again, else the image
        Overture keeps for the selection, else its link fetched again.

        Raises:
            ConflictError: When the asset selects nothing, or Overture no
                longer holds what it selects.
        """
        async with self._database.read_session() as db:
            row = await _require(db, collection_id, art_type)
        if await self._redraw(collection_id, row, art_type, resend=True):
            return
        asset = read_asset(row, art_type.server_asset)
        kept = asset.upload_hash or asset.content_hash
        if kept is not None and await self._image_cache.original(kept) is not None:
            chosen = Chosen(await self._image_cache.read(kept))
        elif asset.url is None:
            raise ConflictError("Overture holds no image to send to it")
        else:
            chosen = await self._chosen(
                art_type,
                SaveCollectionArtRequest(
                    url=asset.url, poster_style=asset.poster_style
                ),
                wait=True,
            )
        await self._send(collection_id, art_type, chosen)

    async def local_image(
        self,
        collection_id: int,
        art_type: ArtType,
        size: ImageSize | None,
        version: str | None,
    ) -> ServedFile:
        """Serve the image Overture last uploaded to a collection, as it keeps it.

        The server keeps its own encoding, so a fetched image the cache lost is
        not found until the next upload; generated art is drawn again.

        Raises:
            NotFoundError: When the collection records no such image.
        """
        async with self._database.read_session() as db:
            row = await _require(db, collection_id, art_type)
        asset = read_asset(row, art_type.server_asset)
        file_hash = asset.content_hash
        if file_hash is None:
            raise NotFoundError("Collection image not found")

        async def restore() -> CachedOriginal:
            if (generation := ledger_generation(asset)) is not None:
                await self._generate(row, art_type, generation)
            if (original := await self._image_cache.original(file_hash)) is None:
                raise NotFoundError("Collection image not found")
            return original

        return await cached_image(
            self._image_cache,
            file_hash,
            restore=restore,
            size=size,
            current=version == file_hash,
        )

    async def adopt(
        self,
        collection_id: int,
        art_type: ArtType,
        url: PublicArtUrl,
        poster_style: CollectionPosterStyle | None,
        planned: Selection | None,
    ) -> bool:
        """Save *url* as the selection of the art in place, as :meth:`match` found.

        The content Overture holds is what the link matched, so it stays and
        so do the copies holding it. Without any, a copy's image was
        matched: the link is kept as the content that copy shows.

        Returns:
            Whether it was saved; ``False`` when the slot's selection is no
            longer *planned*, the one the art in place was matched under.
        """
        kind = art_type.server_asset
        async with self._asset_locks.acquire(collection_lock(collection_id)):
            async with self._database.read_session() as db:
                row = await _require(db, collection_id, art_type)
            held = content(read_asset(row, kind))
            shown = None
            if held is None:
                shown = self._shown_copy(row, art_type)
                if shown is None:
                    raise InvalidRequestError("The collection has no image to adopt")
                held = (await self._selector.fetch(art_type, url, wait=True)).facts
            async with self._database.write_session() as db:
                row = await _require(db, collection_id, art_type)
                if selection(read_asset(row, kind)) != planned:
                    return False
                select_art(row, kind, url, poster_style=poster_style)
                record_content(row, kind, held)
                if shown is not None:
                    destination, ref = shown
                    confirm_delivery(row, kind, destination, ref=ref)
                db.add(row)
        self._art_changed(collection_id)
        return True

    async def remove(
        self, collection_id: int, art_type: ArtType | None, removal: AssetRemoval
    ) -> None:
        """Forget a collection's art, or delete the server's image, or both.

        Without *art_type* both slots are removed. Overture keeps no file of
        collection art, so there is none to delete.

        Raises:
            ConflictError: When a file is to be deleted.
        """
        if removal.delete_file:
            raise ConflictError(NO_COLLECTION_ART_FILE)
        art_types = (art_type,) if art_type is not None else ITEM_ART_TYPES
        async with self._sending(collection_id):
            async with self._database.read_session() as db:
                row = await _require(db, collection_id, art_types[0], managed=True)
            deleted: dict[ArtType, set[tuple[int, str]]] = {
                slot_type: set() for slot_type in art_types
            }
            try:
                if removal.delete_from_server:
                    for slot_type in art_types:
                        await self._remover.delete_collection_art(
                            row, slot_type, deleted[slot_type]
                        )
            except Exception:
                # Copies already deleted no longer show the image, whatever failed.
                if any(deleted.values()):
                    await self._record_removal(collection_id, deleted, forget=False)
                    self._art_changed(collection_id)
                raise
            await self._record_removal(collection_id, deleted, forget=removal.forget)
        self._art_changed(collection_id)

    def _art_changed(self, collection_id: int) -> None:
        """Tell clients the collection's art changed."""
        self._publisher.publish(
            "collection.updated", {"collection_id": collection_id, "titles": False}
        )

    async def _record_removal(
        self,
        collection_id: int,
        deleted: Mapping[ArtType, set[tuple[int, str]]],
        *,
        forget: bool,
    ) -> None:
        """Record each slot's image gone from the copies that deleted it.

        *deleted* names, per slot, the copies by server ID and server item ID
        whose image the server deleted. With *forget* each slot's selection is
        cleared too, and what is still being downloaded for it cancelled.
        """
        async with self._database.write_session() as db:
            row = await _require(db, collection_id, next(iter(deleted)))
            now = utc_now()
            for slot_type, copies in deleted.items():
                kind = slot_type.server_asset
                if forget:
                    clear_selection(row, kind)
                for destination in collection_destinations(
                    row, kind, self._provider_registry
                ):
                    if (destination.server_id, destination.server_item_id) in copies:
                        observe(
                            row,
                            kind,
                            destination,
                            Evidence.DIFFERENT,
                            ref=None,
                        )
            row.updated_at = now
            db.add(row)
            if forget:
                self._downloads.cancel(
                    db,
                    lambda target: (
                        target.collection_id == collection_id
                        and target.asset in deleted
                    ),
                )

    async def match(
        self, collection_id: int, art_type: ArtType, threshold: int
    ) -> ArtMatch:
        """Compare collection candidates with the collection's image."""
        async with self._database.read_session() as db:
            row = await _require(db, collection_id, art_type)
            policy = CandidatePolicy.of(await get_app_settings(db))
        if row.tmdb_collection_id is None:
            raise InvalidRequestError(
                "Set a TMDB collection ID before matching artwork"
            )
        if (reference := await self.reference(row, art_type)) is None:
            raise InvalidRequestError("The collection has no image to match")
        sources = await self._candidates.gather_collection(row, art_type, policy)
        return await self._matcher.match(reference, sources, threshold)

    def _shown_copy(
        self, row: MediaCollection, art_type: ArtType
    ) -> tuple[Destination, str] | None:
        """Return the first copy, lead first, showing an image, and its image link."""
        asset = read_asset(row, art_type.server_asset)
        for part in held_copies(row, self._provider_registry.server_ids()):
            seen = delivery(asset, Destination(part.server_id, part.server_item_id))
            if seen is not None and seen.observed_ref is not None:
                return (
                    Destination(seen.server_id, seen.server_item_id, seen.channel),
                    seen.observed_ref,
                )
        return None

    async def reference(
        self, row: MediaCollection, art_type: ArtType
    ) -> ArtReference | None:
        """Return the art in place, which candidates are compared with.

        The art in place is the content Overture holds, as a local file is a
        title's, else the image a server copy shows; ``None`` when there is
        neither.

        Raises:
            ConflictError: When Overture no longer holds its content.
        """
        if (held := await self._server_copies.held_image(row, art_type)) is not None:
            return ArtReference("the uploaded image", *held)
        if (shown := self._shown_copy(row, art_type)) is None:
            return None
        destination, ref = shown
        return ArtReference(
            "the media server's image",
            await self._server_copies.collection_image(
                self._provider_registry.get(destination.server_copy[0]),
                destination.server_copy[1],
                art_type,
                ref,
            ),
        )


async def _require(
    db: AsyncSession,
    collection_id: int,
    art_type: ArtType,
    *,
    managed: bool = False,
) -> MediaCollection:
    """Return a collection; with *managed*, one Overture may change."""
    if art_type.owned_by_season:
        raise InvalidRequestError("Collections have posters and backgrounds only")
    row = await CollectionRepository(db).get(collection_id)
    if row is None:
        raise NotFoundError("Collection not found")
    if managed and row.rule is None:
        raise ConflictError(UNMANAGED_REFUSAL)
    return row
