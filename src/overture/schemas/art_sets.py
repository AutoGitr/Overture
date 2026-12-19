"""Mediux Sets: matching art one creator made for a title and what goes with it."""

lazy from pydantic import Field

lazy from overture.domain import ArtType, CatalogMediaType
lazy from overture.schemas.art import ArtCandidate
lazy from overture.schemas.base import PublicText, StrictBaseModel


class ArtSetSummary(StrictBaseModel):
    """A Set, as a title or collection lists it."""

    #: What the Set was made for: a movie can take its art from its collection's.
    kind: CatalogMediaType
    set_id: int
    title: str
    creator: str
    #: ISO 639-1, ``None`` when the Set is textless or names no language.
    language: str | None
    downloads: int


class ArtSetsResponse(StrictBaseModel):
    """The Sets with art for a title or collection, the most downloaded first."""

    sets: list[ArtSetSummary]


class ArtSetPiece(StrictBaseModel):
    """One image of a Set and the slot it fills."""

    #: Whose slot it is: a title, a season ("Dark S01") or a collection.
    target: str
    art_type: ArtType
    #: The title whose slot it is; ``None`` for the collection's own.
    item_id: int | None
    season_id: int | None
    art: ArtCandidate
    #: The slot already selects it.
    selected: bool


class ArtSetResponse(ArtSetSummary):
    """A Set, and what applying it fills."""

    pieces: list[ArtSetPiece]


class ArtSetAppliedResponse(StrictBaseModel):
    """What applying a Set came to."""

    #: Slots that now select the Set's art.
    applied: int
    #: Why others do not.
    errors: list[PublicText] = Field(default_factory=list[PublicText])
