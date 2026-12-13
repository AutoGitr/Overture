"""TMDB router - search, and items that are stored on their first selection.

An unsaved item is named by its media type and TMDB ID. Its first art or theme
selection stores it; from then on the item routes serve it.
"""

lazy from typing import Annotated

lazy from fastapi import Path, Query

lazy from overture.dependencies import TmdbItemsDep
lazy from overture.domain import ArtSource, CatalogMediaType, TmdbSearchBy
lazy from overture.routers.auth import authenticated_router
lazy from overture.routers.parameters import (
    ArtTypePath,
    MediaTypePath,
    MediaTypeQuery,
    TmdbCollectionIdPath,
    TmdbIdPath,
)
lazy from overture.routers.responses import SERVICE_RESPONSES, UPLOAD_GONE
lazy from overture.schemas.art import ArtSourcesResponse, SaveArtRequest
lazy from overture.schemas.catalog import CatalogSources
lazy from overture.schemas.library import ItemSelectionResponse
lazy from overture.schemas.themes import SelectThemeRequest
lazy from overture.schemas.tmdb import (
    CollectionArtworkSource,
    TmdbCollectionResponse,
    TmdbItemPreview,
    TmdbPersonSearchResponse,
    TmdbSearchResponse,
)

router = authenticated_router(
    prefix="/tmdb", tags=["tmdb"], responses=SERVICE_RESPONSES
)

SeasonNumQuery = Annotated[
    int | None,
    Query(ge=0, description="Required for season_poster, ignored otherwise"),
]


@router.get("/search")
async def search_tmdb(
    media_type: MediaTypeQuery,
    query: Annotated[str, Query(min_length=1, max_length=200)],
    tmdb_items: TmdbItemsDep,
    by: Annotated[
        TmdbSearchBy, Query(description="What the query searches")
    ] = TmdbSearchBy.TITLE,
) -> TmdbSearchResponse:
    """Search TMDB by title, or for the titles of a person, company or list."""
    return await tmdb_items.search(media_type, query, by)


@router.get("/people/search")
async def search_tmdb_people(
    query: Annotated[str, Query(min_length=1, max_length=200)],
    tmdb_items: TmdbItemsDep,
) -> TmdbPersonSearchResponse:
    """Search TMDB people by name or numeric person ID."""
    return await tmdb_items.search_people(query)


@router.get("/collections/{collection_id}")
async def get_tmdb_collection(
    collection_id: TmdbCollectionIdPath,
    tmdb_items: TmdbItemsDep,
    artwork_source: Annotated[
        CollectionArtworkSource, Query(description="Collection member artwork")
    ] = ArtSource.TMDB,
) -> TmdbCollectionResponse:
    """List the movies of a TMDB collection."""
    return await tmdb_items.collection(collection_id, artwork_source=artwork_source)


@router.get("/{media_type}/{tmdb_id}")
async def get_tmdb_item(
    media_type: MediaTypePath,
    tmdb_id: TmdbIdPath,
    tmdb_items: TmdbItemsDep,
) -> TmdbItemPreview:
    """Describe a TMDB movie or show, naming the stored item it matches."""
    return await tmdb_items.preview(media_type, tmdb_id)


@router.get("/{media_type}/{tmdb_id}/art/{art_type}/sources")
async def get_tmdb_art_sources(
    media_type: Annotated[CatalogMediaType, Path(description="Catalog entry kind")],
    tmdb_id: TmdbIdPath,
    art_type: ArtTypePath,
    tmdb_items: TmdbItemsDep,
    season_num: SeasonNumQuery = None,
) -> ArtSourcesResponse:
    """Fetch artwork options for one slot of an unsaved item."""
    return await tmdb_items.art_sources(media_type, tmdb_id, art_type, season_num)


@router.get("/{media_type}/{tmdb_id}/catalog")
async def get_tmdb_catalog_sources(
    media_type: MediaTypePath,
    tmdb_id: TmdbIdPath,
    tmdb_items: TmdbItemsDep,
) -> CatalogSources:
    """Look up what OvertureDB holds for an unsaved item."""
    return await tmdb_items.catalog_sources(media_type, tmdb_id)


@router.put("/{media_type}/{tmdb_id}/art/{art_type}", responses=UPLOAD_GONE)
async def save_tmdb_art(
    media_type: MediaTypePath,
    tmdb_id: TmdbIdPath,
    art_type: ArtTypePath,
    body: SaveArtRequest,
    *,
    tmdb_items: TmdbItemsDep,
    season_num: SeasonNumQuery = None,
) -> ItemSelectionResponse:
    """Record artwork for a TMDB item, storing the item if it is new."""
    return await tmdb_items.save_art(media_type, tmdb_id, art_type, season_num, body)


@router.put("/{media_type}/{tmdb_id}/theme")
async def select_tmdb_theme(
    media_type: MediaTypePath,
    tmdb_id: TmdbIdPath,
    body: SelectThemeRequest,
    tmdb_items: TmdbItemsDep,
) -> ItemSelectionResponse:
    """Record a theme for a TMDB item, storing the item if it is new."""
    return await tmdb_items.select_theme(media_type, tmdb_id, body)
