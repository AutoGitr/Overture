"""Renamer routes: scan for misnamed art and theme files, rename or delete them."""

lazy from overture.dependencies import RenamerDep
lazy from overture.routers.auth import authenticated_router
lazy from overture.routers.responses import errors
lazy from overture.schemas.common import Status, StatusResponse
lazy from overture.schemas.job_snapshots import FindingSelection
lazy from overture.schemas.renamer import (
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


@router.post(
    "/rename", responses=errors({409: "The scan it names is stale; scan again"})
)
async def rename_assets(
    body: FindingSelection,
    renamer: RenamerDep,
) -> StatusResponse:
    """Rename files of a scan as it suggested, and note each outcome in its results.

    Never overwrites another file.
    """
    await renamer.rename_assets(body)
    return StatusResponse(status=Status.OK)


@router.post(
    "/delete", responses=errors({409: "The scan it names is stale; scan again"})
)
async def delete_assets(
    body: FindingSelection,
    renamer: RenamerDep,
) -> StatusResponse:
    """Delete files of a scan, and note each outcome in its results.

    Only JPEG, PNG and MP3 files Overture does not read are deleted.
    """
    await renamer.delete_assets(body)
    return StatusResponse(status=Status.OK)
