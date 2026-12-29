"""TMDB search and unsaved-item REST schemas."""

lazy from typing import Annotated, Literal

lazy from pydantic import Field

lazy from overture.domain import ArtSource, MediaType
lazy from overture.schemas.base import StrictBaseModel


class TmdbItemResult(StrictBaseModel):
    """A movie or show TMDB found."""

    kind: Literal["item"] = "item"
    media_type: MediaType
    tmdb_id: int
    title: str
    year: int | None = None
    poster_url: str | None = None
    poster_preview_url: str | None = None
    #: The stored item with this TMDB ID, which opens instead.
    existing_item_id: int | None = None
    #: The catalog entry to open when viewing OvertureDB collection members.
    catalog_entry_key: str | None = None


class TmdbCollectionResult(StrictBaseModel):
    """A TMDB collection, which expands into its movies."""

    kind: Literal["collection"] = "collection"
    tmdb_id: int
    title: str
    poster_url: str | None = None
    poster_preview_url: str | None = None


#: Where a TMDB collection's member artwork comes from.
type CollectionArtworkSource = Literal[ArtSource.OVERTUREDB, ArtSource.TMDB]

type TmdbSearchResult = Annotated[
    TmdbItemResult | TmdbCollectionResult, Field(discriminator="kind")
]


class TmdbSearchResponse(StrictBaseModel):
    """TMDB search results: movies or shows first, then collections."""

    results: list[TmdbSearchResult]
    #: The person, company, keyword or list whose titles these are; none for
    #: a title search, or when TMDB found nothing to look up.
    matched: str | None = None


class TmdbPersonResult(StrictBaseModel):
    """A person TMDB found for a TMDB person condition."""

    tmdb_id: int
    name: str
    known_for_department: str | None = None
    profile_url: str | None = None
    profile_preview_url: str | None = None


class TmdbPersonSearchResponse(StrictBaseModel):
    """TMDB person search results."""

    results: list[TmdbPersonResult]


class TmdbCollectionResponse(StrictBaseModel):
    """A TMDB collection with its movies."""

    tmdb_id: int
    title: str
    items: list[TmdbItemResult]


class TmdbSeasonPreview(StrictBaseModel):
    """One season of an unsaved show."""

    season_num: int
    title: str | None = None
    poster_url: str | None = None
    poster_preview_url: str | None = None


class TmdbItemPreview(StrictBaseModel):
    """A movie or show as TMDB describes it, before anything is saved.

    Field names match :class:`MediaItemRead`, so the item view reads both.
    """

    media_type: MediaType
    tmdb_id: int
    title: str
    year: int | None = None
    tvdb_id: int | None = None
    imdb_id: str | None = None
    poster_url: str | None = None
    poster_preview_url: str | None = None
    background_url: str | None = None
    #: The themes OvertureDB and ThemerrDB hold for the title.
    youtube_id_overturedb: str | None = None
    youtube_id_themerrdb: str | None = None
    seasons: list[TmdbSeasonPreview]
    #: The stored item matching these IDs, which opens instead.
    existing_item_id: int | None = None
