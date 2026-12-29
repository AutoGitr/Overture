"""Audit router - compare local assets against media-server state."""

lazy from overture.dependencies import AuditDep
lazy from overture.routers.auth import media_server_router
lazy from overture.routers.responses import errors
lazy from overture.schemas.audit import AuditRequest
lazy from overture.schemas.common import StatusResponse
lazy from overture.schemas.job_snapshots import FindingSelection

router = media_server_router(prefix="/audit", tags=["audit"])


@router.post("/scan")
async def start_audit(
    body: AuditRequest,
    audit: AuditDep,
) -> StatusResponse:
    """Start an audit comparing local assets to current media-server assets."""
    return await audit.start(body)


@router.post(
    "/fix", responses=errors({409: "The audit it names is stale; audit again"})
)
async def fix_audit_findings(
    body: FindingSelection,
    audit: AuditDep,
) -> StatusResponse:
    """Start fixing findings of an audit, then verify each one.

    A title's images are unlocked and refreshed, and its themes deleted from
    the server first; a collection's images and themes are uploaded again.
    """
    return await audit.fix(body)
