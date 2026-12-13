"""Notifications router - when runs are announced, and a test notification."""

lazy from overture.dependencies import NotificationsDep
lazy from overture.routers.auth import authenticated_router
lazy from overture.routers.responses import SERVICE_RESPONSES
lazy from overture.schemas.common import StatusResponse
lazy from overture.schemas.notifications import (
    NotificationSettingsRead,
    NotificationSettingsUpdate,
)

router = authenticated_router(prefix="/notifications", tags=["notifications"])


@router.get("")
async def get_notifications(
    notifications: NotificationsDep,
) -> NotificationSettingsRead:
    """Return where notifications go and when each kind of run sends one."""
    return await notifications.get()


@router.put("")
async def update_notifications(
    body: NotificationSettingsUpdate, notifications: NotificationsDep
) -> NotificationSettingsRead:
    """Save when each kind of run sends a notification."""
    return await notifications.update(body)


@router.post("/test", responses=SERVICE_RESPONSES)
async def send_test_notification(notifications: NotificationsDep) -> StatusResponse:
    """Send a test notification to ``NOTIFY_URL``."""
    return await notifications.test()
