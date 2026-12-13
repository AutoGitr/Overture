"""Renamer routes: scan for misnamed art and theme files, rename or delete them."""

lazy from overture.dependencies import RenamerDep
lazy from overture.routers.auth import authenticated_router
lazy from overture.routers.responses import errors
lazy from overture.schemas.common import StatusResponse
lazy from overture.schemas.renamer import (
    AssetDeleteResponse,
    AssetRenameResponse,
    DeleteRequest,
    RenameRequest,
    ScanRequest,
)

router = authenticated_router(prefix="/renamer", tags=["renamer"])


@router.post("/scan")
async def start_scan(
    body: ScanRequest,
    renamer: RenamerDep,
) -> StatusResponse:
    """Start an asset scan in the background."""
    return await renamer.start_scan(body)


@router.post("/scan/stop")
async def stop_scan(renamer: RenamerDep) -> StatusResponse:
    """Stop a running asset scan."""
    return renamer.stop_scan()


@router.post(
    "/rename", responses=errors({409: "The scan it names is stale; scan again"})
)
async def rename_assets(
    body: RenameRequest,
    renamer: RenamerDep,
) -> AssetRenameResponse:
    """Rename a list of files. Never overwrites existing targets."""
    return await renamer.rename_assets(body)


@router.post(
    "/delete", responses=errors({409: "The scan it names is stale; scan again"})
)
async def delete_assets(
    body: DeleteRequest,
    renamer: RenamerDep,
) -> AssetDeleteResponse:
    """Delete files a scan listed: JPEG, PNG and MP3 files Overture does not read."""
    return await renamer.delete_assets(body)
