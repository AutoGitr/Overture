"""Custom library filters: what they test, what they match, and saved ones."""

lazy from overture.dependencies import LibraryFiltersDep, SavedFiltersDep
lazy from overture.routers.auth import READS_ONLY, media_server_router
lazy from overture.routers.parameters import MediaTypeQuery, SavedFilterIdPath
lazy from overture.schemas.common import StatusResponse
lazy from overture.schemas.library_filters import (
    LibraryFilterCapabilities,
    LibraryFilterMatch,
    LibraryFilterMatchRequest,
    SavedFilterRead,
    SavedFilterWrite,
)

router = media_server_router(prefix="/library/filters", tags=[])


@router.get("/capabilities", tags=["library-filters"])
async def get_library_filter_capabilities(
    filters: LibraryFiltersDep, media_type: MediaTypeQuery
) -> LibraryFilterCapabilities:
    """Describe the fields and sources custom filters of the media type test."""
    return filters.capabilities(media_type)


# What a filter matches changes with the library, so it refreshes with it.
@router.post("/match", openapi_extra=READS_ONLY, tags=["library"])
async def match_library_filter(
    body: LibraryFilterMatchRequest, filters: LibraryFiltersDep
) -> LibraryFilterMatch:
    """Return the titles each of a custom filter's conditions selects."""
    return await filters.match(body)


@router.get("/saved", tags=["library-filters"])
async def list_saved_filters(saved: SavedFiltersDep) -> list[SavedFilterRead]:
    """List every saved filter by name, with the media types it applies to."""
    return await saved.read_all()


@router.post("/saved", tags=["library-filters"])
async def create_saved_filter(
    body: SavedFilterWrite, saved: SavedFiltersDep
) -> SavedFilterRead:
    """Save a custom filter under a name."""
    return await saved.create(body)


@router.put("/saved/{filter_id}", tags=["library-filters"])
async def update_saved_filter(
    filter_id: SavedFilterIdPath, body: SavedFilterWrite, saved: SavedFiltersDep
) -> SavedFilterRead:
    """Rename a saved filter or change its conditions."""
    return await saved.update(filter_id, body)


@router.delete("/saved/{filter_id}", tags=["library-filters"])
async def delete_saved_filter(
    filter_id: SavedFilterIdPath, saved: SavedFiltersDep
) -> StatusResponse:
    """Forget a saved filter."""
    return await saved.delete(filter_id)
