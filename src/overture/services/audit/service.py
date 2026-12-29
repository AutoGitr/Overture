"""Audit route-facing service operations."""

lazy from functools import partial

lazy from overture.config import Settings
lazy from overture.domain import JobKind
lazy from overture.jobs.registry import Jobs
lazy from overture.schemas.audit import (
    AuditRequest,
    AuditResult,
)
lazy from overture.schemas.common import StatusResponse
lazy from overture.schemas.job_snapshots import FindingSelection
lazy from overture.services.audit.compare import run_audit
lazy from overture.services.audit.context import AuditContext
lazy from overture.services.audit.fix import (
    plan_fixes,
    run_audit_fix,
)
lazy from overture.services.job_snapshots import (
    chosen_findings,
    update_findings,
)
lazy from overture.services.storage.trusted_roots import (
    validate_folders_under_trusted_roots,
)
lazy from overture.utils.time import local_now


class AuditService:
    """Consolidated audit domain service."""

    def __init__(
        self,
        *,
        jobs: Jobs,
        context: AuditContext,
        app_config: Settings,
    ) -> None:
        self._jobs = jobs
        self._context = context
        self._app_config = app_config

    async def start(
        self,
        body: AuditRequest,
    ) -> StatusResponse:
        """Start an audit comparing local assets to media-server state."""
        await validate_folders_under_trusted_roots(
            self._context.database, body.movie_folders + body.show_folders
        )

        return StatusResponse.start(
            started=self._jobs.start(
                JobKind.AUDIT,
                lambda job: run_audit(
                    job,
                    body,
                    audit_context=self._context,
                    today=local_now(self._app_config.tzinfo).date(),
                ),
            )
        )

    async def fix(self, chosen: FindingSelection) -> StatusResponse:
        """Start fixing findings of the last audit in one run, then verify each.

        A title's images are unlocked and refreshed, and its themes deleted
        from the server first; a collection's images and themes are uploaded
        again.
        """
        audit = self._jobs[JobKind.AUDIT]
        fixes = plan_fixes(
            await chosen_findings(
                audit, chosen, AuditResult, database=self._context.database
            )
        )
        return StatusResponse.start(
            started=self._jobs.start(
                JobKind.AUDIT_FIX,
                lambda job: run_audit_fix(
                    job,
                    fixes,
                    context=self._context,
                    save=partial(
                        update_findings,
                        audit,
                        chosen.run_id,
                        database=self._context.database,
                        publisher=self._context.publisher,
                    ),
                ),
            )
        )
