"""Settings router - get, update, connectivity test."""

lazy from overture.dependencies import SettingsServiceDep
lazy from overture.routers.auth import authenticated_router
lazy from overture.schemas.settings import (
    AppSettingsRead,
    AppSettingsUpdate,
    ConnectivityStatusResponse,
)

router = authenticated_router(prefix="/settings", tags=["settings"])


@router.get("")
async def get_settings(settings: SettingsServiceDep) -> AppSettingsRead:
    """Return current settings."""
    return await settings.get()


@router.put("")
async def update_settings(
    body: AppSettingsUpdate, settings: SettingsServiceDep
) -> AppSettingsRead:
    """Update settings."""
    return await settings.update(body)


@router.get("/connectivity")
async def check_connectivity(
    settings: SettingsServiceDep,
) -> ConnectivityStatusResponse:
    """Probe every external service and report which are reachable."""
    return await settings.connectivity()
