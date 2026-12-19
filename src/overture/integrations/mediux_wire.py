"""The parts of Mediux's answers that Overture reads, validated as they arrive.

Every field here is required by Mediux's OpenAPI document; a test checks them
against the pinned copy. Fields Overture does not read are ignored.
"""

lazy from pydantic import BaseModel, ConfigDict
lazy from pydantic.alias_generators import to_camel


class MediuxAnswer(BaseModel):
    """What every answer, and every record in one, shares: cached, so frozen."""

    model_config = ConfigDict(frozen=True, alias_generator=to_camel)


class Envelope[DataT](MediuxAnswer):
    """The object every answer carries its data in."""

    data: DataT


class CreatorRecord(MediuxAnswer):
    """Who made an image or a Set."""

    username: str


class MediuxImage(MediuxAnswer):
    """One original image, as a Set's slot names it."""

    id: str
    extension: str
    #: ISO 639-1, ``xx`` for an image without text, or ``None`` when not given.
    language: str | None
    width: int
    height: int


class SetReference(MediuxAnswer):
    """The Set an image belongs to."""

    kind: str
    id: int


class AssetRecord(MediuxImage):
    """One image, as a title lists its art."""

    set: SetReference | None
    creator: CreatorRecord


class MediuxAssets(MediuxAnswer):
    """A title's or season's art, newest first."""

    posters: tuple[AssetRecord, ...]
    backdrops: tuple[AssetRecord, ...]


class MediuxSeason(MediuxAnswer):
    """A season a show lists."""

    id: int
    season_number: int


class ShowDetails(MediuxAnswer):
    """A show and its seasons."""

    seasons: tuple[MediuxSeason, ...]


class CollectionReference(MediuxAnswer):
    """The collection a movie belongs to."""

    id: int


class MovieDetails(MediuxAnswer):
    """A movie and its collection."""

    collection: CollectionReference | None


class SetRecord(MediuxAnswer):
    """A Set, as a title lists it."""

    id: int
    title: str
    creator: CreatorRecord
    language: str | None
    download_count: int


class SetTitle(MediuxAnswer):
    """A title a Set holds art for."""

    id: int
    title: str
    year: int | None
    poster: MediuxImage | None
    backdrop: MediuxImage | None


class SetSeason(MediuxAnswer):
    """A season a Set holds art for."""

    season_number: int
    poster: MediuxImage | None


class SetShow(SetTitle):
    """The show a show Set is for."""

    seasons: tuple[SetSeason, ...]


class SetCollection(SetTitle):
    """The collection a collection Set is for."""

    movies: tuple[SetTitle, ...]


class ShowSet(SetRecord):
    """A show's Set: its art and its seasons'."""

    show: SetShow


class MovieSet(SetRecord):
    """A movie's Set."""

    movie: SetTitle


class CollectionSet(SetRecord):
    """A collection's Set: its art and its movies'."""

    collection: SetCollection


class IndexPart(MediuxAnswer):
    """One chunk a title index is split into."""

    path: str
    updated_at: str


class IndexEntry(MediuxAnswer):
    """One title with published art."""

    id: int
    title: str
    year: int | None
