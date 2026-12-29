"""Themes router - YouTube search and selection."""

lazy from typing import Annotated

lazy from fastapi import Query

lazy from overture.dependencies import ThemesDep
lazy from overture.routers.auth import authenticated_router
lazy from overture.routers.parameters import ItemIdPath
lazy from overture.routers.responses import errors
lazy from overture.schemas.library import ItemSelectionResponse
lazy from overture.schemas.themes import (
    SearchRequest,
    SelectThemeRequest,
    ThemeSearchResponse,
)

router = authenticated_router(tags=["themes"])


@router.get(
    "/themes/search", responses=errors({502: "YouTube did not answer the search"})
)
async def search_youtube(
    params: Annotated[SearchRequest, Query()], themes: ThemesDep
) -> ThemeSearchResponse:
    """Search YouTube for theme music, filtered by configured duration limits."""
    return await themes.search(params)


@router.put("/library/items/{item_id}/theme")
async def select_theme(
    item_id: ItemIdPath, body: SelectThemeRequest, themes: ThemesDep
) -> ItemSelectionResponse:
    """Select an item's theme and download it.

    An item without a local folder only records the choice.
    """
    return await themes.select(item_id, body.youtube_id)
