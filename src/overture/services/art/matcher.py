"""ArtMatcher - pHash-based visual art matching."""

lazy import asyncio
lazy import logging
lazy from dataclasses import dataclass

lazy from overture.db.ledger import local_file, read_asset
lazy from overture.db.models.asset import Asset
lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.models.settings import get_app_settings
lazy from overture.db.session import Database
lazy from overture.db.stored import stored_id
lazy from overture.domain import MATCH_THRESHOLD_DEFAULT, ArtSource, ArtType
lazy from overture.media_servers.registry import ProviderRegistry
lazy from overture.schemas.art import ArtCandidate
lazy from overture.services.art.candidates import (
    ArtCandidates,
    CandidatePolicy,
    CandidateSources,
)
lazy from overture.services.art.match import (
    PERFECT_MATCH_MAX_DISTANCE,
    ArtMatch,
    ArtReference,
)
lazy from overture.services.art.matcher_cache import ArtMatcherCache
lazy from overture.services.art.selection import resolve_art_target
lazy from overture.services.image_workers import ImageWorkers
lazy from overture.services.local_assets.service import LocalAssets
lazy from overture.services.servers.identity import resolve_lead_owner
lazy from overture.services.servers.images import RemoteImages
lazy from overture.utils.errors import NotFoundError, OvertureError, UpstreamError
lazy from overture.utils.failures import Failure, attempt
lazy from overture.utils.hashing import compute_bytes_hash
lazy from overture.utils.image import UnsupportedImageFormatError
lazy from overture.utils.image_fetch import RemoteImageError
lazy from overture.utils.phash import hamming_distance
lazy from overture.utils.text import count_label

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class ImageComparison:
    """How one image compares with the art in place."""

    #: The pHash distance between the two.
    distance: int
    #: The image's original bytes are those of the art in place.
    identical: bool


class ArtMatcher:
    """Matches local art against media server candidates using perceptual hashing."""

    def __init__(
        self,
        *,
        image_workers: ImageWorkers,
        local_assets: LocalAssets,
        provider_registry: ProviderRegistry,
        candidates: ArtCandidates,
        images: RemoteImages,
        cache: ArtMatcherCache | None = None,
        database: Database,
        compare_concurrency: int,
    ) -> None:
        #: Candidate images fetched and hashed at once while matching one slot.
        self._compare_concurrency = compare_concurrency
        self._database = database
        self.image_workers = image_workers
        self._local_assets = local_assets
        self.provider_registry = provider_registry
        self._candidates = candidates
        self._cache = cache or ArtMatcherCache(
            image_workers=image_workers, images=images
        )

    async def close(self) -> None:
        """Stop cache work before its HTTP clients and hash pool."""
        await self._cache.close()

    async def match(
        self, reference: ArtReference, sources: CandidateSources, threshold: int
    ) -> ArtMatch:
        """Compare what *sources* offer with *reference*.

        Candidates narrower than the reference cannot be the same artwork at
        its quality, so they are rejected without a fetch.
        """
        offered = sources.flat()
        wide_enough = [
            candidate
            for candidate in offered
            if not 0 < (candidate.width or 0) < reference.width
        ]
        compared = 0
        pending = iter(wide_enough)
        matches: list[ArtCandidate] = []
        errors = list(sources.errors)

        async def compare(candidate: ArtCandidate) -> None:
            nonlocal compared
            fingerprint = await self._cache.cached_url_phash(
                candidate.preview_url or candidate.url
            )
            # A source may not have made its smaller rendition yet.
            if fingerprint is None and candidate.preview_url:
                fingerprint = await self._cache.cached_url_phash(candidate.url)
            if fingerprint is None:
                return
            try:
                distance = hamming_distance(reference.fingerprint, fingerprint)
            except ValueError as exc:
                logger.debug("Could not compare a candidate: %s", exc)
                return
            compared += 1
            if distance > threshold:
                return
            identical = (
                await attempt(
                    "Perfect match check",
                    self._holds(candidate.url, reference.content_hash),
                )
                if reference.content_hash and distance <= PERFECT_MATCH_MAX_DISTANCE
                else False
            )
            if isinstance(identical, Failure):
                errors.append(f"perfect-match verification failed: {identical.reason}")
            matches.append(
                candidate.model_copy(
                    update={"hamming": distance, "perfect_match": identical is True}
                )
            )

        async def consume() -> None:
            for candidate in pending:
                await compare(candidate)

        async with asyncio.TaskGroup() as group:
            for _ in range(min(self._compare_concurrency, len(wide_enough))):
                group.create_task(consume())

        if failed := len(wide_enough) - compared:
            errors.append(f"could not compare {count_label(failed, 'candidate')}")
        matches.sort(
            key=lambda match: (
                not match.perfect_match,
                match.hamming,
                -match.area,
                match.source != ArtSource.TMDB,
            )
        )
        return ArtMatch(
            reference,
            matches,
            compared=compared,
            rejected=len(offered) - len(wide_enough),
            errors=errors,
        )

    async def _holds(self, url: str, content_hash: str) -> bool:
        """Whether the original image at *url* has the bytes *content_hash* names."""
        return compute_bytes_hash((await self._cache.fetch(url)).data) == content_hash

    async def _server_active_art_url(
        self, item: MediaItem, art_type: ArtType, season_id: int | None
    ) -> str | None:
        """Return the art URL currently selected on the lead server, if any.

        Raises:
            UpstreamError: When the server cannot be asked.
        """
        try:
            owner = await resolve_lead_owner(
                stored_id(item),
                art_type,
                season_id,
                database=self._database,
                provider_registry=self.provider_registry,
            )
            if owner is None:
                return None
            return await owner.provider.current_image_url(
                owner.server_item_id, art_type
            )
        except OvertureError as exc:
            logger.debug(
                "Could not read the media server's %s of item %s: %s",
                art_type,
                item.id,
                exc,
            )
            raise UpstreamError(
                "Could not read media-server artwork selection"
            ) from exc

    async def _remote_reference(
        self, item: MediaItem, art_type: ArtType, season_id: int | None, saved: Asset
    ) -> ArtReference | None:
        """Return the media server's image, else the saved URL's, as the reference.

        Raises:
            UpstreamError: When the server cannot be asked or the image read.
        """
        shown = await self._server_active_art_url(item, art_type, season_id)
        # A server with no selected image can use the saved URL as reference.
        # A failed server lookup is an error, not evidence that its image is absent.
        url = shown or saved.url
        if not url:
            return None
        fingerprint = await self._cache.cached_url_phash(url, fresh=True)
        if fingerprint is None:
            raise UpstreamError("Could not read remote artwork reference")
        return ArtReference(
            "the media server's image" if shown else "the saved URL's image",
            fingerprint,
        )

    async def compare(self, url: str, reference: ArtReference) -> ImageComparison:
        """Return how the image at *url* compares with the art in place.

        It is compared as local art matching compares candidates: by the
        pHash distance, and by its original bytes when they are known.

        Raises:
            UpstreamError: When the image cannot be fetched or read.
        """
        try:
            data = (await self._cache.fetch(url)).data
            fingerprint = await self.image_workers.compute_from_bytes(data)
        except (RemoteImageError, UnsupportedImageFormatError) as exc:
            raise UpstreamError(
                f"could not compare with the art in place: {exc}"
            ) from exc
        return ImageComparison(
            distance=hamming_distance(reference.fingerprint, fingerprint),
            identical=compute_bytes_hash(data) == reference.content_hash,
        )

    async def match_item_art(
        self,
        item_id: int,
        art_type: ArtType,
        threshold: int = MATCH_THRESHOLD_DEFAULT,
        season_id: int | None = None,
        *,
        include_overturedb: bool,
        refresh: bool = True,
    ) -> ArtMatch:
        """Compare provider candidates with the slot's current reference image.

        The local file is the reference when there is one. Its recorded facts
        are refreshed first, so the comparison and the database agree on what
        is on disk; without a local file the media server's current image, then
        the saved URL, is used instead. A caller that has just refreshed the
        item passes ``refresh=False``.

        Raises:
            NotFoundError: When the title or season is gone.
            ConflictError: When the local file cannot be read.
            UpstreamError: When the media server's image cannot be read.
        """
        if refresh:
            await self._local_assets.refresh_locked(
                item_id, kinds={art_type.server_asset}
            )
        async with self._database.read_session() as session:
            target = await resolve_art_target(session, item_id, art_type, season_id)
            if target is None:
                raise NotFoundError("artwork target does not exist")
            policy = CandidatePolicy.of(await get_app_settings(session))
        slot = read_asset(target.owner, art_type.server_asset)
        file = local_file(slot)
        reference = (
            ArtReference.of_file(file)
            if file is not None
            else await self._remote_reference(target.item, art_type, season_id, slot)
        )
        if reference is None:
            return ArtMatch(None)
        sources = await self._candidates.gather(
            target.item,
            art_type,
            season_id=season_id,
            season_num=target.season.season_num if target.season else None,
            policy=policy,
            include_overturedb=include_overturedb,
            ranked=False,
        )
        return await self.match(reference, sources, threshold)
