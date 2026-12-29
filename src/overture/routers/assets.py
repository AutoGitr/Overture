"""Assets router - Assets runs, and removing art and themes."""

lazy from overture.dependencies import AssetsDep, RemovalsDep, RemoverDep
lazy from overture.routers.auth import authenticated_router
lazy from overture.schemas.asset_runs import AssetsRequest, AssetsRunResponse
lazy from overture.schemas.removal import (
    AssetRemovalRequest,
    AssetRemovalResult,
    RemovalOptions,
    RemovalTarget,
)

router = authenticated_router(prefix="/assets", tags=["assets"])


@router.post("")
async def start_assets(body: AssetsRequest, assets: AssetsDep) -> AssetsRunResponse:
    """Start selected Assets jobs."""
    return assets.start_run(body)


@router.post("/removal-options")
async def get_removal_options(
    target: RemovalTarget, remover: RemoverDep
) -> RemovalOptions:
    """Say what each removal choice would change for items or collections."""
    return await remover.options(target)


@router.post("/removal")
async def remove_assets(
    body: AssetRemovalRequest, removals: RemovalsDep
) -> AssetRemovalResult:
    """Forget art or themes, delete their local files or the servers' copies."""
    return await removals.run(body)
