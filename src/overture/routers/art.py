"""Art router - uploads, removal options, and each item art slot.

Every artwork operation acts on one slot, and a slot is named by the item, the
art type, and - for season artwork - the season. All three live in the request
line, so a body carries only what is being written.
"""

lazy from typing import Annotated, Any

lazy from fastapi import Query, Request

lazy from overture.dependencies import ArtDep, ArtSetsDep, ArtUploadsDep, RemoverDep
lazy from overture.domain import MATCH_THRESHOLD_DEFAULT, MATCH_THRESHOLD_MAX
lazy from overture.routers.auth import authenticated_router
lazy from overture.routers.parameters import (
    ArtTypePath,
    ItemIdPath,
    SeasonIdQuery,
    SetIdPath,
    SetKindPath,
)
lazy from overture.routers.responses import SERVER_CANNOT, UPLOAD_GONE, errors
lazy from overture.schemas.art import (
    ArtMatchResponse,
    ArtSourcesResponse,
    ArtUploadResponse,
    SaveArtRequest,
)
lazy from overture.schemas.art_sets import (
    ArtSetAppliedResponse,
    ArtSetApplyRequest,
    ArtSetResponse,
    ArtSetsResponse,
)
lazy from overture.schemas.common import StatusResponse
lazy from overture.schemas.library import ItemSelectionResponse
lazy from overture.schemas.removal import (
    ArtRemoval,
    AssetRemoval,
    RemovalOptions,
    RemovalTarget,
)
lazy from overture.utils.image_fetch import MAX_IMAGE_BYTES

router = authenticated_router(tags=["art"])

#: The upload body is the image file itself.
_IMAGE_BODY: dict[str, Any] = {
    "requestBody": {
        "required": True,
        "content": {
            "application/octet-stream": {
                "schema": {"type": "string", "format": "binary"}
            }
        },
    }
}


@router.post(
    "/art/uploads",
    openapi_extra=_IMAGE_BODY,
    max_body_size=MAX_IMAGE_BYTES,
    responses=errors({415: "It is not a JPEG or PNG"}),
)
async def upload_art(request: Request, uploads: ArtUploadsDep) -> ArtUploadResponse:
    """Keep an uploaded JPEG or PNG until an art slot selects it.

    Save it into a slot by sending the returned ``upload_hash`` in place of a
    link.
    """
    return await uploads.store(await request.body())


@router.get("/library/items/{item_id}/art/{art_type}/sources")
async def get_art_sources(
    item_id: ItemIdPath,
    art_type: ArtTypePath,
    art: ArtDep,
    season_id: SeasonIdQuery = None,
    *,
    media_servers: Annotated[
        bool,
        Query(
            description="Ask the media servers even when the settings leave them out"
        ),
    ] = False,
) -> ArtSourcesResponse:
    """Fetch art options from TMDB, Mediux, OvertureDB and the media servers."""
    return await art.get_sources(
        item_id=item_id,
        art_type=art_type,
        season_id=season_id,
        media_servers=media_servers,
    )


@router.post("/library/items/{item_id}/art/{art_type}/match")
async def match_art(
    item_id: ItemIdPath,
    art_type: ArtTypePath,
    art: ArtDep,
    season_id: SeasonIdQuery = None,
    threshold: Annotated[
        int, Query(ge=0, le=MATCH_THRESHOLD_MAX)
    ] = MATCH_THRESHOLD_DEFAULT,
) -> ArtMatchResponse:
    """Run pHash match for one slot."""
    return await art.match(
        item_id=item_id,
        art_type=art_type,
        season_id=season_id,
        threshold=threshold,
    )


@router.put("/library/items/{item_id}/art/{art_type}", responses=UPLOAD_GONE)
async def save_art(
    item_id: ItemIdPath,
    art_type: ArtTypePath,
    body: SaveArtRequest,
    art: ArtDep,
    season_id: SeasonIdQuery = None,
) -> ItemSelectionResponse:
    """Record the chosen artwork for one slot and enqueue its download.

    An item without a local folder only records the choice.
    """
    return await art.save(
        item_id=item_id,
        art_type=art_type,
        body=body,
        season_id=season_id,
    )


@router.delete("/library/items/{item_id}/art/{art_type}", responses=SERVER_CANNOT)
async def remove_art(
    item_id: ItemIdPath,
    art_type: ArtTypePath,
    removal: Annotated[ArtRemoval, Query()],
    art: ArtDep,
) -> StatusResponse:
    """Forget a slot's art, delete its local file or the server's copy."""
    return await art.remove(item_id, art_type, removal, removal.season_id)


@router.delete("/library/items/{item_id}/art", responses=SERVER_CANNOT)
async def remove_all_art(
    item_id: ItemIdPath, removal: Annotated[AssetRemoval, Query()], art: ArtDep
) -> StatusResponse:
    """Remove every art slot of an item and its seasons."""
    return await art.remove(item_id, "art", removal)


@router.get("/library/items/{item_id}/art-sets")
async def list_art_sets(item_id: ItemIdPath, sets: ArtSetsDep) -> ArtSetsResponse:
    """List the Mediux Sets with art for a title, the most downloaded first."""
    return await sets.for_item(item_id)


@router.get("/library/items/{item_id}/art-sets/{kind}/{set_id}")
async def get_art_set(
    item_id: ItemIdPath, kind: SetKindPath, set_id: SetIdPath, sets: ArtSetsDep
) -> ArtSetResponse:
    """Show what a Set holds for a title and its seasons, or for its franchise."""
    return await sets.of_item(item_id, kind, set_id)


@router.post("/library/items/{item_id}/art-sets/{kind}/{set_id}")
async def apply_art_set(
    item_id: ItemIdPath,
    kind: SetKindPath,
    set_id: SetIdPath,
    body: ArtSetApplyRequest,
    sets: ArtSetsDep,
) -> ArtSetAppliedResponse:
    """Choose a Set's art for the slots named, and enqueue its downloads."""
    return await sets.apply_to_item(item_id, kind, set_id, body.slots)


@router.post("/art/removal-options")
async def get_removal_options(
    target: RemovalTarget, remover: RemoverDep
) -> RemovalOptions:
    """Say what each removal choice would change for items or collections."""
    return await remover.options(target)
