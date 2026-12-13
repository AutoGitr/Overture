"""Byte-for-byte comparison of remote artwork with the local file."""

lazy import asyncio
lazy import logging

lazy from overture.domain import PERFECT_MATCH_ONLY
lazy from overture.schemas.art import ArtCandidate
lazy from overture.services.art.matcher_cache import ArtMatcherCache
lazy from overture.utils.failures import Failure, attempt
lazy from overture.utils.hashing import compute_bytes_hash

#: Previews can differ slightly from identical originals, so only candidates
#: this close are fetched in full and compared byte for byte.
PERFECT_MATCH_MAX_DISTANCE = 1

logger = logging.getLogger(__name__)


def comparison_threshold(threshold: int) -> int:
    """Return the pHash distance an Assets run with *threshold* compares within.

    Every run compares as far as a perfect match can sit, so a byte-identical
    original is found whatever distance the run accepts otherwise.
    """
    return max(threshold, PERFECT_MATCH_MAX_DISTANCE)


def accepts(threshold: int, *, distance: int | None, identical: bool) -> bool:
    """Whether an Assets run with *threshold* takes an image this close to the file.

    A perfect match is always accepted; any other only within *threshold*.
    """
    return identical or (
        threshold != PERFECT_MATCH_ONLY
        and distance is not None
        and distance <= threshold
    )


def accepted_matches(matches: list[ArtCandidate], threshold: int) -> list[ArtCandidate]:
    """Return the matches an Assets run with *threshold* accepts, in order."""
    return [
        match
        for match in matches
        if accepts(
            threshold, distance=match.hamming, identical=bool(match.perfect_match)
        )
    ]


async def remote_matches_file(
    url: str, content_hash: str, *, cache: ArtMatcherCache
) -> bool:
    """Return whether the original image at *url* has the bytes *content_hash* names.

    Raises:
        RemoteImageError: When it cannot be fetched, or is not a usable image.
    """
    image = await cache.fetch(url)
    return compute_bytes_hash(image.data) == content_hash


async def annotate_perfect_matches(
    content_hash: str,
    matches: list[ArtCandidate],
    *,
    cache: ArtMatcherCache,
) -> list[str]:
    """Mark close matches whose original bytes are the ones *content_hash* names.

    Mutates *matches* in place; returns failures that prevented verification.
    """
    close = [
        match
        for match in matches
        if match.hamming is not None
        and match.hamming <= PERFECT_MATCH_MAX_DISTANCE
        and match.url
    ]
    outcomes = await asyncio.gather(
        *(
            attempt(
                "Perfect match check",
                remote_matches_file(match.url, content_hash, cache=cache),
            )
            for match in close
        )
    )
    errors: list[str] = []
    for match, outcome in zip(close, outcomes, strict=True):
        if isinstance(outcome, Failure):
            errors.append(f"perfect-match verification failed: {outcome.reason}")
        elif outcome:
            match.perfect_match = True
    return errors
