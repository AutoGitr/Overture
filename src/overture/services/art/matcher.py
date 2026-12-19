"""ArtMatcher - pHash-based visual art matching."""

lazy import asyncio
lazy import logging
lazy from dataclasses import dataclass, field, replace

lazy from overture.config import Settings
lazy from overture.db.ledger import FileFacts, local_file, read_asset
lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.models.season import Season
lazy from overture.db.models.settings import get_app_settings
lazy from overture.db.session import Database
lazy from overture.db.stored import stored_id
lazy from overture.domain import MATCH_THRESHOLD_DEFAULT, ArtSource, ArtType
lazy from overture.integrations.proxy import ProxyClientManager
lazy from overture.media_servers.registry import ProviderRegistry
lazy from overture.schemas.art import ArtCandidate, ArtMatchResponse, MatchReference
lazy from overture.services.art.candidates import ArtCandidates, CandidatePolicy
lazy from overture.services.art.matcher_cache import ArtMatcherCache
lazy from overture.services.art.perfect_match import (
    annotate_perfect_matches,
    remote_matches_file,
)
lazy from overture.services.art.selection import resolve_art_target
lazy from overture.services.image_workers import ImageWorkers
lazy from overture.services.local_assets.service import LocalAssets
lazy from overture.services.servers.identity import resolve_lead_owner
lazy from overture.utils.errors import OvertureError, UpstreamError
lazy from overture.utils.image_fetch import RemoteImageError
lazy from overture.utils.phash import hamming_distance

logger = logging.getLogger(__name__)


@dataclass(slots=True, frozen=True)
class ArtMatchOutcome:
    """A slot's match response, with the local file it was compared with."""

    response: ArtMatchResponse
    #: The local file's facts when it was the reference.
    local_file: FileFacts | None = None


@dataclass(slots=True, frozen=True)
class CandidateComparison:
    """How a slot's candidates compared with its reference image."""

    #: Candidates within the threshold, nearest first.
    matches: list[ArtCandidate]
    #: Candidates narrower than the reference, rejected without a fetch.
    prefiltered: int
    compared: int
    #: Candidates whose image could not be fetched or hashed.
    failed: int
    #: Why candidate sources could not be asked.
    errors: list[str] = field(default_factory=list[str])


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
        image_clients: ProxyClientManager,
        cache: ArtMatcherCache | None = None,
        app_config: Settings,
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
            image_workers=image_workers,
            provider_registry=provider_registry,
            image_clients=image_clients,
            app_config=app_config,
        )

    async def close(self) -> None:
        """Stop cache work before its HTTP clients and hash pool."""
        await self._cache.close()

    async def match_candidates(
        self,
        reference_phash: str,
        candidates: list[ArtCandidate],
        threshold: int = MATCH_THRESHOLD_DEFAULT,
        reference_width: int = 0,
    ) -> CandidateComparison:
        """Compare *reference_phash* against candidate images.

        Candidates narrower than the reference cannot be the same artwork at
        its quality, so they are counted as prefiltered without a fetch.
        """
        filtered = [
            candidate
            for candidate in candidates
            if not (
                reference_width
                and (width := candidate.width or 0)
                and width < reference_width
            )
        ]
        compared = 0
        pending = iter(filtered)
        results: list[ArtCandidate] = []

        async def compare(candidate: ArtCandidate) -> None:
            nonlocal compared
            candidate_phash = await self._cache.cached_url_phash(
                candidate.preview_url or candidate.url
            )
            # A source may not have made its smaller rendition yet.
            if candidate_phash is None and candidate.preview_url:
                candidate_phash = await self._cache.cached_url_phash(candidate.url)
            if candidate_phash is None:
                return
            try:
                distance = hamming_distance(reference_phash, candidate_phash)
            except ValueError as exc:
                logger.debug("Could not compare a candidate: %s", exc)
                return
            compared += 1
            if distance <= threshold:
                results.append(candidate.model_copy(update={"hamming": distance}))

        async def consume() -> None:
            for candidate in pending:
                await compare(candidate)

        async with asyncio.TaskGroup() as group:
            for _ in range(min(self._compare_concurrency, len(filtered))):
                group.create_task(consume())

        results.sort(
            key=lambda match: (
                match.hamming,
                -match.area,
                0 if match.source == ArtSource.TMDB else 1,
            )
        )
        return CandidateComparison(
            matches=results,
            prefiltered=len(candidates) - len(filtered),
            compared=compared,
            failed=len(filtered) - compared,
        )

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
            return await owner.provider.get_active_art_url(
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

    async def _phash_from_remote_reference(
        self,
        item: MediaItem,
        art_type: ArtType,
        *,
        season_id: int | None,
        saved_url: str | None,
    ) -> tuple[str, MatchReference] | None:
        """Return a reference pHash from the server image, else the saved URL.

        Raises:
            UpstreamError: When the server cannot be asked or the image read.
        """
        server_active_url = await self._server_active_art_url(item, art_type, season_id)
        # A server with no selected image can use the saved URL as reference.
        # A failed server lookup is an error, not evidence that its image is absent.
        reference_url = server_active_url or saved_url
        if not reference_url:
            return None

        logger.debug(
            "Item %s has no local %s; matching against the %s",
            item.id,
            art_type,
            "media server's image" if server_active_url else "saved URL",
        )
        fingerprint = await self._cache.cached_url_phash(reference_url, fresh=True)
        if fingerprint is None:
            raise UpstreamError("Could not read remote artwork reference")
        return fingerprint, "media_server" if server_active_url else "saved_url"

    async def _match_against_candidates(
        self,
        item: MediaItem,
        season: Season | None,
        art_type: ArtType,
        *,
        include_overturedb: bool,
        reference_phash: str,
        reference_width: int,
        threshold: int,
    ) -> CandidateComparison:
        """Gather candidates under current settings and score them."""
        async with self._database.read_session() as session:
            policy = CandidatePolicy.of(await get_app_settings(session))
        sources = await self._candidates.gather(
            item,
            art_type,
            season_id=season.id if season else None,
            season_num=season.season_num if season else None,
            policy=policy,
            include_overturedb=include_overturedb,
            ranked=False,
        )
        comparison = await self.match_candidates(
            reference_phash,
            sources.flat(),
            threshold,
            reference_width=reference_width,
        )
        return replace(comparison, errors=sources.errors)

    async def compare(
        self, url: str, *, fingerprint: str | None, content_hash: str | None
    ) -> ImageComparison:
        """Return how the image at *url* compares with the art in place.

        It is compared as local art matching compares candidates: by the
        pHash distance with *fingerprint*, and by its original bytes when
        *content_hash* names those of the art in place.

        Raises:
            UpstreamError: When either image cannot be fetched or read.
        """
        if fingerprint is None:
            raise UpstreamError("the art in place could not be decoded")
        try:
            identical = content_hash is not None and await remote_matches_file(
                url, content_hash, cache=self._cache
            )
            remote = await self._cache.cached_url_phash(url)
        except RemoteImageError as exc:
            raise UpstreamError(
                f"could not compare with the art in place: {exc}"
            ) from exc
        if remote is None:
            raise UpstreamError("could not compare with the art in place: unreadable")
        return ImageComparison(
            distance=hamming_distance(fingerprint, remote),
            identical=identical,
        )

    async def answer(
        self,
        comparison: CandidateComparison,
        held: str | None,
        *,
        reference: MatchReference,
    ) -> ArtMatchResponse:
        """Report *comparison*, the matches identical to the image *held* first.

        *held* is the hash of the image compared, when Overture holds its file.
        """
        errors = list(comparison.errors)
        if held is not None:
            errors.extend(await self.annotate_perfect(held, comparison.matches))
        return ArtMatchResponse(
            # Python's sort is stable, so matches keep their distance order.
            matches=sorted(
                comparison.matches, key=lambda match: not match.perfect_match
            ),
            total_compared=comparison.compared,
            prefiltered=comparison.prefiltered,
            failed=comparison.failed,
            errors=errors,
            reference=reference,
        )

    async def annotate_perfect(
        self, content_hash: str, matches: list[ArtCandidate]
    ) -> list[str]:
        """Mark the close *matches* whose original bytes *content_hash* names.

        Returns the failures that kept a match from being verified.
        """
        return await annotate_perfect_matches(content_hash, matches, cache=self._cache)

    async def match_item_art(
        self,
        item_id: int,
        art_type: ArtType,
        threshold: int = MATCH_THRESHOLD_DEFAULT,
        season_id: int | None = None,
        *,
        include_overturedb: bool,
        refresh: bool = True,
    ) -> ArtMatchOutcome:
        """Compare provider candidates with the slot's current reference image.

        The local file is the reference when there is one. Its recorded facts
        are refreshed first, so the comparison and the database agree on what
        is on disk; without a local file the media server's current image, then
        the saved URL, is used instead. A caller that has just refreshed the
        item passes ``refresh=False``.
        """
        if refresh:
            await self._local_assets.refresh_locked(
                item_id, source="art.match", kinds={art_type.server_asset}
            )
        async with self._database.read_session() as session:
            target = await resolve_art_target(session, item_id, art_type, season_id)
            if target is None:
                return ArtMatchOutcome(
                    ArtMatchResponse(errors=["artwork target does not exist"])
                )
            item, season = target.item, target.season
            slot = read_asset(target.owner, art_type.server_asset)
        facts = local_file(slot)

        reference: MatchReference
        if facts is not None:
            if facts.fingerprint is None:
                return ArtMatchOutcome(
                    ArtMatchResponse(errors=["local artwork could not be decoded"])
                )
            reference_phash, reference = facts.fingerprint, "local_file"
            reference_width = facts.width or 0
        else:
            try:
                remote = await self._phash_from_remote_reference(
                    item, art_type, season_id=season_id, saved_url=slot.url
                )
            except OvertureError as exc:
                return ArtMatchOutcome(ArtMatchResponse(errors=[str(exc)]))
            if remote is None:
                return ArtMatchOutcome(
                    ArtMatchResponse(
                        reason="no local file, media-server image or saved URL "
                        "to compare against"
                    )
                )
            reference_phash, reference = remote
            reference_width = 0

        comparison = await self._match_against_candidates(
            item,
            season,
            art_type,
            include_overturedb=include_overturedb,
            reference_phash=reference_phash,
            reference_width=reference_width,
            threshold=threshold,
        )

        return ArtMatchOutcome(
            await self.answer(
                comparison, facts.file_hash if facts else None, reference=reference
            ),
            local_file=facts,
        )
