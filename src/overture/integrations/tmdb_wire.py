"""The parts of TMDB's answers that Overture reads, validated as they arrive.

Unknown fields belong to TMDB and are ignored. TMDB leaves out or nulls what it
does not know, so only what every answer of a kind has is required.
"""

lazy from typing import Annotated

lazy from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, RootModel


def _or_empty(value: object) -> object:
    return () if value is None else value


#: A list TMDB may write as null when it holds nothing.
type Listed[T] = Annotated[tuple[T, ...], BeforeValidator(_or_empty)]


class TmdbAnswer(BaseModel):
    """What every answer, and every record in one, shares: cached, so frozen."""

    model_config = ConfigDict(frozen=True)


class NamedRecord(TmdbAnswer):
    """A company, network or keyword."""

    name: str | None = None


class FoundRecord(NamedRecord):
    """A company or keyword, by its ID."""

    id: int


class TitleRecord(TmdbAnswer):
    """A movie, show or collection; a movie has a title and the others a name."""

    id: int
    title: str | None = None
    name: str | None = None
    release_date: str | None = None
    first_air_date: str | None = None
    poster_path: str | None = None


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
    """A person; a search leaves out the biography."""

    id: int
    name: str | None = None
    known_for_department: str | None = None
    profile_path: str | None = None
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
    name: str | None = None
    description: str | None = None


class CollectionAnswer(TitleRecord):
    """A collection and the movies it groups."""

    parts: Listed[TitleRecord] = ()
    overview: str | None = None


class SeasonRecord(TmdbAnswer):
    """One season of a show."""

    season_number: int
    name: str | None = None
    episode_count: int | None = None
    poster_path: str | None = None


class ExternalIds(TmdbAnswer):
    """A title's IDs elsewhere."""

    tvdb_id: int | None = None
    imdb_id: str | None = None


class CollectionRecord(TmdbAnswer):
    """The collection a movie belongs to."""

    id: int | None = None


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

    imdb_id: str | None = None
    backdrop_path: str | None = None
    belongs_to_collection: CollectionRecord | None = None
    seasons: Listed[SeasonRecord] = ()
    original_language: str | None = None
    origin_country: Listed[str] = ()
    vote_average: float | None = None
    vote_count: int | None = None
    production_companies: Listed[NamedRecord] = ()
    networks: Listed[NamedRecord] = ()
    status: str | None = None
    last_air_date: str | None = None
    external_ids: ExternalIds = ExternalIds()
    keywords: KeywordsRecord = KeywordsRecord()
    watch_providers: WatchProviders = Field(
        default=WatchProviders(), validation_alias="watch/providers"
    )

    @property
    def known_imdb_id(self) -> str | None:
        """The IMDb ID, which a movie also carries itself."""
        return self.external_ids.imdb_id or self.imdb_id or None

    @property
    def known_tvdb_id(self) -> int | None:
        """The TVDB ID; TMDB writes 0 for one it does not know."""
        return self.external_ids.tvdb_id or None

    @property
    def collection_id(self) -> int | None:
        """The collection a movie belongs to."""
        collection = self.belongs_to_collection
        return (collection.id or None) if collection is not None else None


class ImageRecord(TmdbAnswer):
    """One image."""

    file_path: str | None = None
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
