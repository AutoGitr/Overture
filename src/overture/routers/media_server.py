"""Media Server router - the configured servers' libraries and web links."""

lazy from overture.dependencies import ServerListingDep
lazy from overture.routers.auth import media_server_router
lazy from overture.schemas.media_server import ServerLibraryRead, ServerWebLinksRead

router = media_server_router(prefix="/media-server", tags=["media-server"])


@router.get(
    "/libraries",
)
async def list_server_libraries(listing: ServerListingDep) -> list[ServerLibraryRead]:
    """List the servers' movie and show libraries, the lead server's first."""
    return await listing.libraries()


@router.get(
    "/links",
)
async def get_server_web_links(listing: ServerListingDep) -> list[ServerWebLinksRead]:
    """Return where each server's web app opens items and collections."""
    return await listing.web_links()
