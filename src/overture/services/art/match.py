"""What comparing artwork candidates with the image in place found."""

lazy from dataclasses import dataclass, field

lazy from overture.db.ledger import FileFacts
lazy from overture.domain import PERFECT_MATCH_ONLY
lazy from overture.schemas.art import ArtCandidate, ArtMatchResponse
lazy from overture.utils.errors import ConflictError
lazy from overture.utils.text import count_label

#: Previews can differ slightly from identical originals, so only candidates
#: this close are fetched in full and compared byte for byte.
PERFECT_MATCH_MAX_DISTANCE = 1

#: Why artwork candidates were not compared.
_REJECTED = "rejected on size or aspect ratio"


@dataclass(frozen=True, slots=True)
class ArtReference:
    """The image candidates are compared with."""

    #: What it is, as a status names it: "the local file".
    name: str
    fingerprint: str
    #: The hash of its original bytes, when Overture has them.
    content_hash: str | None = None
    #: Its width in pixels, when known; a narrower candidate is not compared.
    width: int = 0

    @classmethod
    def of_file(cls, file: FileFacts) -> ArtReference:
        """Return a title's local file as the reference.

        Raises:
            ConflictError: When the file is no image Overture can read.
        """
        if file.fingerprint is None:
            raise ConflictError("the local file could not be decoded")
        return cls("the local file", file.fingerprint, file.file_hash, file.width or 0)


@dataclass(frozen=True, slots=True)
class ArtMatch:
    """How one slot's candidates compared with its reference."""

    #: The image compared with, or ``None`` when the slot has none.
    reference: ArtReference | None
    #: Candidates within the threshold: identical ones first, then the nearest.
    matches: list[ArtCandidate] = field(default_factory=list[ArtCandidate])
    compared: int = 0
    #: Candidates narrower than the reference, rejected without a fetch.
    rejected: int = 0
    #: What kept the comparison from being complete.
    errors: list[str] = field(default_factory=list[str])

    def _rejected_note(self) -> str:
        return f", {self.rejected} {_REJECTED}" if self.rejected else ""

    def unmatched(self, threshold: int) -> str:
        """Say why no candidate matched within *threshold*."""
        if self.reference is None:
            return "no local file, media-server image or saved URL to compare against"
        if not self.compared:
            return (
                f"{count_label(self.rejected, 'candidate')} {_REJECTED}"
                if self.rejected
                else "no candidates returned by enabled artwork providers"
            )
        within = (
            "no perfect match for"
            if threshold == PERFECT_MATCH_ONLY
            else f"nothing within distance {threshold} of"
        )
        return f"{within} {self.reference.name}{self._rejected_note()}"

    def incomplete(self) -> str:
        """What a status adds when not everything could be compared."""
        return (
            f"; incomplete comparison: {'; '.join(self.errors)}" if self.errors else ""
        )

    def response(self, threshold: int) -> ArtMatchResponse:
        """Report the matches within *threshold*."""
        if self.matches and self.reference is not None:
            identical = sum(match.perfect_match for match in self.matches)
            status = (
                f"Matched {len(self.matches)} of {self.compared} compared with "
                f"{self.reference.name}"
                + (f", {identical} identical to it" if identical else "")
                + self._rejected_note()
                + self.incomplete()
            )
        elif self.errors:
            status = f"Error - {'; '.join(self.errors)}"
        else:
            status = f"No match - {self.unmatched(threshold)}"
        return ArtMatchResponse(matches=self.matches, status=status)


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
        if accepts(threshold, distance=match.hamming, identical=match.perfect_match)
    ]
