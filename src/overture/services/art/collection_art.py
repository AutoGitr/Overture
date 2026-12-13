"""Artwork of media-server collections: candidates, uploads and matching."""

lazy import logging
lazy from collections.abc import Callable, Mapping

lazy from fastapi.responses import FileResponse
lazy from sqlmodel.ext.asyncio.session import AsyncSession

lazy from overture import protocols
lazy from overture.config import Settings
lazy from overture.db.ledger import (
    ContentFacts,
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
lazy from overture.integrations.proxy import ProxyClientManager
lazy from overture.media_servers.registry import ProviderRegistry
lazy from overture.repositories.collection_items import CollectionItemRepository
lazy from overture.repositories.collections import CollectionRepository
lazy from overture.schemas.art import (
    ArtCandidate,
    ArtMatchResponse,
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
lazy from overture.services.art.choice import ArtSelector, require_valid_aspect_ratio
lazy from overture.services.art.matcher import ArtMatcher
lazy from overture.services.art.uploads import ArtUploads
lazy from overture.services.collections.copies import held_copies
lazy from overture.services.collections.destinations import (
    collection_destinations,
    place_collection,
)
lazy from overture.services.collections.locks import COLLECTIONS_LOCK
lazy from overture.services.image_workers import ImageWorkers
lazy from overture.services.removal import NO_COLLECTION_ART_FILE, AssetRemover
lazy from overture.services.server_copies import ServerCopies
lazy from overture.services.storage.image_cache import CachedOriginal, ImageCache
lazy from overture.services.storage.responses import cached_image_response
lazy from overture.utils.art_urls import PublicArtUrl
lazy from overture.utils.errors import (
    ConflictError,
    InvalidRequestError,
    NotFoundError,
)
lazy from overture.utils.image import inspect_saved_image
lazy from overture.utils.image_fetch import (
    RATE_LIMIT_RETRIES,
    fetch_image,
    raise_if_rate_limited,
)
lazy from overture.utils.locks import KeyedLock
lazy from overture.utils.threads import owned_thread
lazy from overture.utils.time import utc_now

logger = logging.getLogger(__name__)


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
        app_config: Settings,
        database: Database,
        asset_locks: KeyedLock[int | str],
        matcher: ArtMatcher,
        image_workers: ImageWorkers,
        publisher: protocols.EventPublisher,
        provider_registry: ProviderRegistry,
        candidates: ArtCandidates,
        image_clients: ProxyClientManager,
        image_cache: ImageCache,
        selector: ArtSelector,
        uploads: ArtUploads,
        remover: AssetRemover,
        server_copies: ServerCopies,
    ) -> None:
        self._remover = remover
        self._server_copies = server_copies
        self._config = app_config
        self._database = database
        self._asset_locks = asset_locks
        self._matcher = matcher
        self._image_workers = image_workers
        self._publisher = publisher
        self._provider_registry = provider_registry
        self._candidates = candidates
        self._image_clients = image_clients
        self._image_cache = image_cache
        self._selector = selector
        self._uploads = uploads

    async def found(self, collection_id: int, art_type: ArtType) -> ArtSourcesResponse:
        """Offer the collection art its sources have, best first."""
        async with self._database.read_session() as db:
            row = await _require(db, collection_id, art_type)
            policy = CandidatePolicy.of(await get_app_settings(db))
        return await self._found(row, art_type, policy)

    async def _found(
        self, row: MediaCollection, art_type: ArtType, policy: CandidatePolicy
    ) -> ArtSourcesResponse:
        sources = await self._candidates.gather_collection(row, art_type, policy)
        return ArtSourcesResponse(
            sources=sources.by_source,
            current_url=read_asset(row, art_type.server_asset).url,
        )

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
        found = await self._found(row, art_type, policy)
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
        return found.model_copy(
            update={
                "sources": in_source_order(
                    {
                        **found.sources,
                        **from_members,
                        ArtSource.GENERATED: generated,
                    }
                )
            }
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
    ) -> StatusResponse:
        """Apply a choice someone is waiting on; refuse it while its host is paused.

        Raises:
            UnavailableError: While the link's host is paused.
        """
        if body.url is not None:
            raise_if_rate_limited(body.url)
        return await self._apply(collection_id, art_type, body, rate_limit_retries=0)

    async def apply(
        self,
        collection_id: int,
        art_type: ArtType,
        body: SaveCollectionArtRequest,
    ) -> StatusResponse:
        """Apply a choice a background run made, waiting out a host's rate limits."""
        return await self._apply(
            collection_id, art_type, body, rate_limit_retries=RATE_LIMIT_RETRIES
        )

    async def _apply(
        self,
        collection_id: int,
        art_type: ArtType,
        body: SaveCollectionArtRequest,
        *,
        rate_limit_retries: int,
    ) -> StatusResponse:
        """Upload validated bytes and record their art slot.

        Art to generate is generated from the collection's title and group, kept
        in the image cache, and recorded as generated so a new title, or a
        cache that lost it, generates it again.

        Raises:
            InvalidRequestError: When a poster link has no poster style, or
                a background has one.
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
            generated = await self._generate(row, art_type, generation)
            await self._choose(
                collection_id,
                art_type,
                SaveCollectionArtRequest(upload_hash=generated.file_hash),
                generated=generation,
            )
        else:
            await self._choose(
                collection_id, art_type, body, rate_limit_retries=rate_limit_retries
            )
        return StatusResponse(status=Status.OK)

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
    ) -> CachedOriginal:
        """Generate the collection's art as *generation* says, into the cache."""
        original = await self._image_cache.store_original(
            await self._render(row, art_type, generation)
        )
        await self._image_cache.thumb(original)
        return original

    async def _choose(
        self,
        collection_id: int,
        art_type: ArtType,
        body: SaveCollectionArtRequest,
        *,
        generated: ArtGeneration | None = None,
        rate_limit_retries: int = 0,
    ) -> None:
        """Record a choice; a link is fetched with *rate_limit_retries*."""
        selection = await self._selector.select(art_type, body)
        kind = art_type.server_asset
        if isinstance(selection.source, ContentFacts):
            content = selection.source
            data, media_type = await self._uploads.read(content.content_hash)
        else:
            data, media_type, content = await self._fetch(
                selection.source, art_type, rate_limit_retries=rate_limit_retries
            )

        def record(row: MediaCollection) -> None:
            if isinstance(selection.source, ContentFacts):
                select_upload(row, kind, content.content_hash, generated=generated)
            elif selection.stored_url:
                select_art(
                    row, kind, selection.stored_url, poster_style=body.poster_style
                )
            else:
                # A media-server image has no link, and a stored one names other art.
                clear_selection(row, kind)
            record_content(row, kind, content)

        await self._send(collection_id, art_type, data, media_type, record)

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
        if resend or generated.file_hash != asset.upload_hash:
            await self._choose(
                collection_id,
                art_type,
                SaveCollectionArtRequest(upload_hash=generated.file_hash),
                generated=generation,
            )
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
        if kept is None or await self._image_cache.original(kept) is None:
            if asset.url is None:
                raise ConflictError("Overture holds no image to send to it")
            await self._choose(
                collection_id,
                art_type,
                SaveCollectionArtRequest(
                    url=asset.url, poster_style=asset.poster_style
                ),
            )
            return
        content = await self._uploads.facts(kept)
        data, media_type = await self._uploads.read(kept)

        def record(saved: MediaCollection) -> None:
            record_content(saved, art_type.server_asset, content)

        await self._send(collection_id, art_type, data, media_type, record)

    async def _send(
        self,
        collection_id: int,
        art_type: ArtType,
        data: bytes,
        media_type: str,
        record: Callable[[MediaCollection], None],
    ) -> None:
        """Upload an image to every server copy, then *record* it and the copies.

        Each copy is recorded as holding the content, named by the image link
        the server lists for it now. An inactive collection has no server copy,
        so the content is only recorded; the sync that puts the collection back
        sends it. When a copy fails after others took the image, those are
        recorded before the error is raised.
        """
        kind = art_type.server_asset
        async with (
            self._asset_locks.acquire(COLLECTIONS_LOCK),
            self._asset_locks.acquire(f"collection:{collection_id}"),
        ):
            async with self._database.read_session() as db:
                row = await _require(db, collection_id, art_type)
            delivered: list[tuple[Destination, str | None]] = []
            try:
                for destination in collection_destinations(
                    row, kind, self._provider_registry
                ):
                    provider = self._provider_registry.get(destination.server_id or 0)
                    copy_id = destination.server_item_id or ""
                    await self._provider_registry.collections(
                        provider.server_id
                    ).upload_art(copy_id, art_type, data, media_type)
                    delivered.append(
                        (
                            destination,
                            await provider.get_collection_image_url(copy_id, art_type),
                        )
                    )
            except Exception:
                # A copy that took the image shows it: the choice is recorded,
                # and the copies it missed are sent it by the next sync.
                if delivered:
                    await self._record_sent(collection_id, art_type, record, delivered)
                    await self._art_changed(collection_id)
                raise
            await self._record_sent(collection_id, art_type, record, delivered)
        await self._art_changed(collection_id)

    async def _record_sent(
        self,
        collection_id: int,
        art_type: ArtType,
        record: Callable[[MediaCollection], None],
        delivered: list[tuple[Destination, str | None]],
    ) -> None:
        """*record* the content sent, and each copy in *delivered* holding it."""
        kind = art_type.server_asset
        async with self._database.write_session() as db:
            row = await _require(db, collection_id, art_type)
            record(row)
            now = utc_now()
            place_collection(row, self._provider_registry)
            for destination, server_url in delivered:
                confirm_delivery(row, kind, destination, ref=server_url, at=now)
            row.updated_at = now
            db.add(row)

    async def _fetch(
        self, url: str, art_type: ArtType, *, rate_limit_retries: int
    ) -> tuple[bytes, str, ContentFacts]:
        """Download a chosen link, keep it in the image cache and describe it.

        Raises:
            OvertureError: When its shape is outside the tolerance.
        """
        trusted = self._config.is_trusted_media_server_url(url)
        fetched = await fetch_image(
            url,
            await self._image_clients.get_client(url),
            allow_private=trusted,
            headers=self._provider_registry.download_headers(url),
            rate_limit_retries=rate_limit_retries,
        )
        image = await owned_thread(inspect_saved_image, fetched.data)
        async with self._database.read_session() as db:
            await require_valid_aspect_ratio(db, art_type, image.width, image.height)
        phash = await self._image_workers.compute_from_bytes(fetched.data)
        original = await self._image_cache.store_original(fetched.data)
        await self._image_cache.thumb(original)
        return (
            fetched.data,
            fetched.media_type,
            ContentFacts(original.file_hash, phash, image.width, image.height),
        )

    async def local_image(
        self,
        collection_id: int,
        art_type: ArtType,
        size: ImageSize | None,
        version: str | None,
    ) -> FileResponse:
        """Serve the image Overture last uploaded to a collection, as it keeps it.

        The server keeps its own encoding, so a fetched image the cache lost is
        not found until the next upload; generated art is drawn again.

        Raises:
            NotFoundError: When the collection records no such image.
        """
        async with self._database.read_session() as db:
            row = await _require(db, collection_id, art_type)
        file_hash = read_asset(row, art_type.server_asset).content_hash
        if file_hash is None:
            raise NotFoundError("Collection image not found")

        async def restore() -> CachedOriginal:
            if (generated := await self._regenerated(row, art_type)) is None:
                raise NotFoundError("Collection image not found")
            return generated

        return await cached_image_response(
            self._image_cache,
            file_hash,
            restore=restore,
            size=size,
            current=version == file_hash,
        )

    async def _regenerated(
        self, row: MediaCollection, art_type: ArtType
    ) -> CachedOriginal | None:
        """Draw the asset's generated art again, if that gives its content."""
        asset = read_asset(row, art_type.server_asset)
        if (generation := ledger_generation(asset)) is None:
            return None
        generated = await self._generate(row, art_type, generation)
        return generated if generated.file_hash == asset.content_hash else None

    async def uploaded(
        self, row: MediaCollection, art_type: ArtType
    ) -> ContentFacts | None:
        """Return the content Overture holds for the asset, fingerprinted.

        Content recorded without a fingerprint is fingerprinted from the copy
        Overture keeps, drawing generated art again if the cache lost it, and
        saved.

        Returns:
            The content, or ``None`` when Overture holds none for the asset.

        Raises:
            ConflictError: When Overture no longer holds the image.
        """
        kind = art_type.server_asset
        held = content(read_asset(row, kind))
        if held is None or held.fingerprint is not None:
            return held
        if await self._image_cache.original(held.content_hash) is None:
            await self._regenerated(row, art_type)
        kept = await self._uploads.facts(held.content_hash)
        async with (
            self._asset_locks.acquire(f"collection:{row.id}"),
            self._database.write_session() as db,
        ):
            saved = await CollectionRepository(db).get_listed(row.id or 0)
            # Another upload may have replaced the content meanwhile.
            if saved is not None and read_asset(saved, kind).content_hash == (
                kept.content_hash
            ):
                record_content(saved, kind, kept)
                db.add(saved)
        return kept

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
        async with self._asset_locks.acquire(f"collection:{collection_id}"):
            async with self._database.read_session() as db:
                row = await _require(db, collection_id, art_type)
            held = content(read_asset(row, kind))
            shown = None
            if held is None:
                shown = self._shown_copy(row, art_type)
                if shown is None:
                    raise InvalidRequestError("The collection has no image to adopt")
                _, _, held = await self._fetch(
                    url, art_type, rate_limit_retries=RATE_LIMIT_RETRIES
                )
            async with self._database.write_session() as db:
                row = await _require(db, collection_id, art_type)
                if selection(read_asset(row, kind)) != planned:
                    return False
                select_art(row, kind, url, poster_style=poster_style)
                record_content(row, kind, held)
                if shown is not None:
                    destination, ref = shown
                    confirm_delivery(row, kind, destination, ref=ref, at=utc_now())
                db.add(row)
        await self._art_changed(collection_id)
        return True

    async def remove(
        self, collection_id: int, art_type: ArtType | None, removal: AssetRemoval
    ) -> StatusResponse:
        """Forget a collection's art, or delete the server's image, or both.

        Without *art_type* both slots are removed. Overture keeps no file of
        collection art, so there is none to delete.

        Raises:
            ConflictError: When a file is to be deleted, or the server
                cannot delete artwork.
        """
        if removal.delete_file:
            raise ConflictError(NO_COLLECTION_ART_FILE)
        art_types = (art_type,) if art_type is not None else ITEM_ART_TYPES
        async with (
            self._asset_locks.acquire(COLLECTIONS_LOCK),
            self._asset_locks.acquire(f"collection:{collection_id}"),
        ):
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
                    await self._art_changed(collection_id)
                raise
            await self._record_removal(collection_id, deleted, forget=removal.forget)
        await self._art_changed(collection_id)
        return StatusResponse(status=Status.OK)

    async def _art_changed(self, collection_id: int) -> None:
        """Tell clients the collection's art changed."""
        await self._publisher.broadcast(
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
        cleared too.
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
                            row, kind, destination, Evidence.DIFFERENT, ref=None, at=now
                        )
            row.updated_at = now
            db.add(row)

    async def match(
        self, collection_id: int, art_type: ArtType, threshold: int
    ) -> ArtMatchResponse:
        """Compare collection candidates with the collection's image.

        The image Overture last uploaded is the reference, as a local file is
        an item's; without one the media server's image is.
        """
        async with self._database.read_session() as db:
            row = await _require(db, collection_id, art_type)
        if row.tmdb_collection_id is None:
            raise InvalidRequestError(
                "Set a TMDB collection ID before matching artwork"
            )
        if (in_place := await self.in_place(row, art_type)) is None:
            raise InvalidRequestError("The collection has no image to match")
        reference, held = in_place
        sources = await self.found(collection_id, art_type)
        candidates = CandidateSources(sources.sources).flat()
        comparison = await self._matcher.match_candidates(
            reference, candidates, threshold
        )
        errors = list(comparison.errors)
        if held is not None:
            errors.extend(
                await self._matcher.annotate_perfect(held, comparison.matches)
            )
        return ArtMatchResponse(
            matches=sorted(
                comparison.matches, key=lambda match: not match.perfect_match
            ),
            total_compared=comparison.compared,
            prefiltered=comparison.prefiltered,
            failed=comparison.failed,
            errors=errors,
            reference="local_file" if held else "media_server",
        )

    def _shown_copy(
        self, row: MediaCollection, art_type: ArtType
    ) -> tuple[Destination, str] | None:
        """Return the first copy, lead first, showing an image, and its image link."""
        asset = read_asset(row, art_type.server_asset)
        for part in held_copies(row, self._provider_registry.server_ids()):
            seen = delivery(asset, Destination(part.server_id, part.server_item_id))
            if seen is not None and seen.observed_ref is not None:
                return (
                    Destination(
                        seen.server_id, seen.server_item_id, seen.channel, seen.required
                    ),
                    seen.observed_ref,
                )
        return None

    async def in_place(
        self, row: MediaCollection, art_type: ArtType
    ) -> tuple[str, str | None] | None:
        """Return the fingerprint of the art in place, and its hash if Overture has it.

        The art in place is the content Overture holds, else the image a server
        copy shows; ``None`` when there is neither.

        Raises:
            ConflictError: When Overture no longer holds its content.
        """
        facts = await self.uploaded(row, art_type)
        if facts is not None and facts.fingerprint is not None:
            return facts.fingerprint, facts.content_hash
        if (shown := self._shown_copy(row, art_type)) is None:
            return None
        destination, ref = shown
        fingerprint = await self._server_copies.collection_image(
            self._provider_registry.get(destination.server_id or 0),
            destination.server_item_id or "",
            art_type,
            ref,
        )
        return fingerprint, None


async def _require(
    db: AsyncSession,
    collection_id: int,
    art_type: ArtType,
    *,
    managed: bool = False,
) -> MediaCollection:
    """Return a listed collection; with *managed*, one Overture may change."""
    if art_type.owned_by_season:
        raise InvalidRequestError("Collections have posters and backgrounds only")
    row = await CollectionRepository(db).get_listed(collection_id)
    if row is None:
        raise NotFoundError("Collection not found")
    if managed and await CollectionRepository(db).rule(collection_id) is None:
        raise ConflictError(UNMANAGED_REFUSAL)
    return row
