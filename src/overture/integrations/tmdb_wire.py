"""The parts of TMDB's answers that Overture reads, validated as they arrive.

Unknown fields belong to TMDB and are ignored. TMDB leaves out or nulls what it
does not know, so only what every answer of a kind has is required.
"""

lazy from datetime import date
lazy from typing import Annotated

lazy from pydantic import (
    AfterValidator,
    AliasChoices,
    AliasPath,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    RootModel,
)

lazy from overture.catalog_contract.contract import canonical_art_url
lazy from overture.utils.time import parse_calendar_date

_TMDB_IMAGE_BASE = "https://image.tmdb.org/t/p/original"


def _or_empty(value: object) -> object:
    return () if value is None else value


def _or_none(value: object) -> object:
    return value or None


def _or_blank(value: object) -> object:
    return value or ""


def _image_url(path: str | None) -> str | None:
    """Return the canonical original-size URL of a TMDB image path."""
    try:
        return canonical_art_url(f"{_TMDB_IMAGE_BASE}{path}") if path else None
    except ValueError:
        return None


#: A list TMDB may write as null when it holds nothing.
type Listed[T] = Annotated[tuple[T, ...], BeforeValidator(_or_empty)]
#: A text or ID TMDB writes as empty, 0 or null when it knows none.
type Known[T] = Annotated[T | None, BeforeValidator(_or_none)]
#: A name TMDB may leave empty or null.
type Name = Annotated[str, BeforeValidator(_or_blank)]
#: The address of an image, from the path TMDB gives.
type ImageUrl = Annotated[str | None, BeforeValidator(_image_url)]


class TmdbAnswer(BaseModel):
    """What every answer, and every record in one, shares: cached, so frozen."""

    model_config = ConfigDict(frozen=True)


class NamedRecord(TmdbAnswer):
    """A company, network or keyword."""

    name: str | None = None


class FoundRecord(TmdbAnswer):
    """A company or keyword, by its ID."""

    tmdb_id: int = Field(validation_alias="id")
    name: Name = ""


class TitleRecord(TmdbAnswer):
    """A movie, show or collection as TMDB lists it."""

    tmdb_id: int = Field(validation_alias="id")
    #: A movie has a title, and a show or collection a name.
    title: Name = Field(default="", validation_alias=AliasChoices("title", "name"))
    release_date: Annotated[date | None, BeforeValidator(parse_calendar_date)] = Field(
        default=None, validation_alias=AliasChoices("release_date", "first_air_date")
    )
    poster_url: ImageUrl = Field(default=None, validation_alias="poster_path")

    @property
    def year(self) -> int | None:
        """The year it came out."""
        return self.release_date.year if self.release_date else None

    @property
    def released(self) -> date:
        """When it came out; one TMDB has not dated sorts after every other."""
        return self.release_date or date.max


class CreditRecord(TitleRecord):
    """A title a person is credited in: a cast credit's role, a crew one's job."""

    character: str | None = None
    department: str | None = None
    job: str | None = None


class CreditsAnswer(TmdbAnswer):
    """A person's credits."""

    cast: Listed[CreditRecord] = ()
    crew: Listed[CreditRecord] = ()


class PersonRecord(TmdbAnswer):
    """An actor, director, writer or producer; a search leaves out the biography."""

    model_config = ConfigDict(frozen=True, str_strip_whitespace=True)

    tmdb_id: int = Field(validation_alias="id")
    name: Name = ""
    known_for_department: Known[str] = None
    profile_url: ImageUrl = Field(default=None, validation_alias="profile_path")
    biography: str | None = None


class ResultsPage[RecordT](TmdbAnswer):
    """One page of a search, chart or discovery."""

    results: tuple[RecordT, ...]
    total_pages: int = 1


class ListRecord(TitleRecord):
    """A title on a public list, which mixes movies and shows."""

    media_type: str | None = None


class ListPage(TmdbAnswer):
    """One page of a public list, with the list's own details."""

    results: tuple[ListRecord, ...]
    # Required: without it a list cut short would look complete, and drop members.
    total_pages: int
    name: Known[str] = None
    description: Known[str] = None


def _oldest_first(parts: tuple[TitleRecord, ...]) -> tuple[TitleRecord, ...]:
    return tuple(
        sorted(parts, key=lambda part: (part.released, part.title, part.tmdb_id))
    )


class CollectionAnswer(TitleRecord):
    """A collection and the movies it groups."""

    parts: Annotated[Listed[TitleRecord], AfterValidator(_oldest_first)] = ()
    overview: Known[str] = None


class SeasonRecord(TmdbAnswer):
    """One season of a show."""

    season_num: int = Field(validation_alias="season_number")
    title: Known[str] = Field(default=None, validation_alias="name")
    episode_count: Known[int] = None
    poster_url: ImageUrl = Field(default=None, validation_alias="poster_path")


class KeywordsRecord(TmdbAnswer):
    """A title's keywords, which a movie and a show list under different names."""

    keywords: Listed[NamedRecord] = ()
    results: Listed[NamedRecord] = ()


class ProviderRecord(TmdbAnswer):
    """A streaming service."""

    provider_name: str | None = None


class RegionProviders(TmdbAnswer):
    """Who offers a title in one region."""

    flatrate: Listed[ProviderRecord] = ()


class WatchProviders(TmdbAnswer):
    """Who offers a title, by region."""

    results: dict[str, RegionProviders] = Field(default_factory=dict)


class DetailsAnswer(TitleRecord):
    """A movie or show, with what the request asked TMDB to append."""

    background_url: ImageUrl = Field(default=None, validation_alias="backdrop_path")
    imdb_id: Known[str] = Field(
        default=None,
        validation_alias=AliasChoices(AliasPath("external_ids", "imdb_id"), "imdb_id"),
    )
    tvdb_id: Known[int] = Field(
        default=None, validation_alias=AliasPath("external_ids", "tvdb_id")
    )
    #: The TMDB collection a movie belongs to.
    collection_id: Known[int] = Field(
        default=None, validation_alias=AliasPath("belongs_to_collection", "id")
    )
    seasons: Listed[SeasonRecord] = ()
    original_language: Known[str] = None
    origin_country: Listed[str] = ()
    vote_average: float | None = None
    vote_count: int | None = None
    production_companies: Listed[NamedRecord] = ()
    networks: Listed[NamedRecord] = ()
    status: Known[str] = None
    last_air_date: Annotated[date | None, BeforeValidator(parse_calendar_date)] = None
    keywords: KeywordsRecord = KeywordsRecord()
    watch_providers: WatchProviders = Field(
        default=WatchProviders(), validation_alias="watch/providers"
    )

    @property
    def tracked_seasons(self) -> tuple[SeasonRecord, ...]:
        """The seasons with episodes; announced ones hold nothing yet."""
        return tuple(season for season in self.seasons if season.episode_count)

    @property
    def season_titles(self) -> dict[int, str | None]:
        """The titles of the tracked seasons, by number."""
        return {season.season_num: season.title for season in self.tracked_seasons}


class ImageRecord(TmdbAnswer):
    """One image."""

    url: ImageUrl = Field(default=None, validation_alias="file_path")
    width: int = 0
    height: int = 0
    iso_639_1: str | None = None


class ImagesAnswer(TmdbAnswer):
    """The images of a title, season, collection or person."""

    posters: Listed[ImageRecord] = ()
    backdrops: Listed[ImageRecord] = ()
    profiles: Listed[ImageRecord] = ()


class NameEntry(TmdbAnswer):
    """TMDB's English name for a language or country code."""

    iso_639_1: str | None = None
    iso_3166_1: str | None = None
    english_name: str | None = None


class NamesAnswer(RootModel[tuple[NameEntry, ...]]):
    """Every language or country TMDB names."""

    model_config = ConfigDict(frozen=True)
