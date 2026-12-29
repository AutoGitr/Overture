"""Library router - items and seasons."""

lazy from typing import Annotated

lazy from fastapi import Query
lazy from fastapi.responses import Response

lazy from overture.dependencies import LibraryDep
lazy from overture.domain import ArtType, MediaType
lazy from overture.routers.auth import authenticated_router
lazy from overture.routers.parameters import (
    ArtTypePath,
    ImageCacheKeyQuery,
    ImageSizeQuery,
    ImageVersionQuery,
    ItemIdPath,
    SeasonIdQuery,
)
lazy from overture.schemas.library import (
    FolderRootsResponse,
    ItemIds,
    ItemsMonitored,
    LibrarySectionRead,
    MediaItemListResponse,
    MediaItemRead,
    SeasonRead,
)
lazy from overture.schemas.records import DatabaseRecord
lazy from overture.web.served import bytes_response, file_response

MediaTypeFilter = Annotated[
    MediaType | None, Query(description="Only items of this media type")
]

router = authenticated_router(prefix="/library", tags=["library"])


@router.get("/items/{item_id}/provider-art", response_class=Response)
async def proxy_item_provider_art(
    item_id: ItemIdPath,
    library: LibraryDep,
    art_type: Annotated[
        ArtType, Query(alias="type", description="Which artwork slot")
    ] = ArtType.POSTER,
    season_id: SeasonIdQuery = None,
    size: ImageSizeQuery = None,
    _cache_key: ImageCacheKeyQuery = None,
) -> Response:
    """Proxy the art the media server shows for an item or one of its seasons."""
    return bytes_response(
        await library.proxy_item_provider_art(item_id, art_type, season_id, size)
    )


@router.get("/libraries")
async def get_libraries(
    library: LibraryDep, media_type: MediaTypeFilter = None
) -> list[LibrarySectionRead]:
    """Return all distinct libraries for a media type, with counts and titles."""
    return await library.get_libraries(media_type)


@router.get("/folder-roots")
async def get_folder_roots(library: LibraryDep) -> FolderRootsResponse:
    """Return unique root folder paths derived from media item folder values."""
    return await library.get_folder_roots()


@router.get("/items", response_model=MediaItemListResponse)
async def list_items(
    library: LibraryDep, media_type: MediaTypeFilter = None
) -> Response:
    """List all visible media items; the client filters, searches and sorts."""
    return bytes_response(await library.list_items(media_type=media_type))


@router.get("/items/{item_id}")
async def get_item(item_id: ItemIdPath, library: LibraryDep) -> MediaItemRead:
    """Get a single media item."""
    return await library.get_item(item_id)


@router.get("/items/{item_id}/record")
async def get_item_record(item_id: ItemIdPath, library: LibraryDep) -> DatabaseRecord:
    """Return the item's stored rows and what the API derives from them."""
    return await library.item_record(item_id)


@router.patch("/items")
async def set_items_monitored(
    body: ItemsMonitored, library: LibraryDep
) -> ItemsMonitored:
    """Set whether titles are monitored; answers with those there are."""
    return await library.set_monitored(body)


@router.post("/items/removal")
async def remove_items(body: ItemIds, library: LibraryDep) -> ItemIds:
    """Remove titles from Overture alone; answers with those there were.

    Local files and the media servers' own titles are kept.
    """
    return await library.remove_items(body)


@router.get("/items/{item_id}/seasons")
async def get_seasons(item_id: ItemIdPath, library: LibraryDep) -> list[SeasonRead]:
    """Get season list for a show."""
    return await library.get_seasons(item_id)


@router.get("/items/{item_id}/local-image/{art_type}", response_class=Response)
async def serve_local_image(
    item_id: ItemIdPath,
    art_type: ArtTypePath,
    library: LibraryDep,
    *,
    season_id: SeasonIdQuery = None,
    size: ImageSizeQuery = None,
    version: ImageVersionQuery = None,
) -> Response:
    """Serve the art stored locally for an item or one of its seasons."""
    return file_response(
        await library.serve_local_image(
            item_id, art_type, season_id=season_id, size=size, version=version
        )
    )
