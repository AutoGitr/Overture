"""Audit route-facing service operations."""

lazy from collections.abc import Mapping, Sequence
lazy from datetime import datetime

lazy from overture.config import Settings
lazy from overture.db.session import Database
lazy from overture.jobs.registry import BackgroundJobRegistry
lazy from overture.media_servers.registry import ProviderRegistry
lazy from overture.schemas.audit import (
    AuditRefreshTarget,
    AuditRequest,
    AuditThemeDeleteTarget,
    FixAuditRequest,
)
lazy from overture.schemas.common import StatusResponse
lazy from overture.services.art.collection_art import CollectionArtService
lazy from overture.services.audit.compare import run_audit
lazy from overture.services.audit.context import AuditContext
lazy from overture.services.audit.fix import (
    AuditRowKey,
    RowFix,
    audit_row_key,
    patch_audit_snapshot,
    run_audit_fix,
)
lazy from overture.services.downloads.theme import DownloadThemeHandler
lazy from overture.services.image_workers import ImageWorkers
lazy from overture.services.job_snapshots import patch_snapshot, require_snapshot_keys
lazy from overture.services.local_assets.service import LocalAssets
lazy from overture.services.servers.copies import ServerCopies
lazy from overture.services.storage.trusted_roots import (
    validate_folders_under_trusted_roots,
)
lazy from overture.utils.time import local_now
lazy from overture.ws.events import EventPublisher


class AuditService:
    """Consolidated audit domain service."""

    def __init__(
        self,
        *,
        background_jobs: BackgroundJobRegistry,
        provider_registry: ProviderRegistry,
        local_assets: LocalAssets,
        image_workers: ImageWorkers,
        publisher: EventPublisher,
        database: Database,
        collection_art: CollectionArtService,
        server_copies: ServerCopies,
        theme_handler: DownloadThemeHandler,
        app_config: Settings,
    ) -> None:
        self._jobs = background_jobs
        self._provider_registry = provider_registry
        self._local_assets = local_assets
        self._image_workers = image_workers
        self._publisher = publisher
        self._database = database
        self._collection_art = collection_art
        self._server_copies = server_copies
        self._theme_handler = theme_handler
        self._app_config = app_config

    def _audit_context(self) -> AuditContext:
        return AuditContext(
            provider_registry=self._provider_registry,
            asset_storage=self._local_assets.asset_storage,
            local_assets=self._local_assets,
            image_workers=self._image_workers,
            server_copies=self._server_copies,
            database=self._database,
            collection_art=self._collection_art,
            theme_handler=self._theme_handler,
            publisher=self._publisher,
        )

    async def start(
        self,
        body: AuditRequest,
    ) -> StatusResponse:
        """Start an audit comparing local assets to media-server state."""
        await validate_folders_under_trusted_roots(
            self._database, body.movie_folders + body.show_folders
        )

        audit_context = self._audit_context()
        return StatusResponse.start(
            started=self._jobs.library_gate.start(
                "audit",
                self._jobs.audit,
                lambda context: run_audit(
                    body,
                    context,
                    audit_context=audit_context,
                    today=local_now(self._app_config.tzinfo).date(),
                ),
            )
        )

    def stop(self) -> StatusResponse:
        """Stop a running audit."""
        return StatusResponse.stop(stopping=self._jobs.audit.request_stop())

    async def fix(self, body: FixAuditRequest) -> StatusResponse:
        """Start fixing selected findings in one run, then verify each.

        Item images are unlocked and refreshed, collection images uploaded
        again; themes have their server theme deleted before their item is
        refreshed.
        """
        await self._require_current_snapshot(
            body.snapshot_finished_at, [*body.targets, *body.themes]
        )
        return self._start_fix(
            body.snapshot_finished_at, art=body.targets, themes=body.themes
        )

    def stop_fix(self) -> StatusResponse:
        """Stop fixing audit findings; rows not yet settled keep no outcome."""
        return StatusResponse.stop(stopping=self._jobs.audit_fix.request_stop())

    async def _require_current_snapshot(
        self,
        snapshot_finished_at: datetime,
        targets: Sequence[AuditRefreshTarget | AuditThemeDeleteTarget],
    ) -> None:
        """Reject actions not present in the named audit result view."""
        await require_snapshot_keys(
            self._jobs.audit,
            snapshot_finished_at,
            collection="results",
            database=self._database,
            requested=(audit_row_key(target) for target in targets),
            row_key=audit_row_key,
            stale_message="Audit results are stale; reopen the popup",
        )

    def _start_fix(
        self,
        snapshot_finished_at: datetime,
        *,
        art: Sequence[AuditRefreshTarget],
        themes: Sequence[AuditThemeDeleteTarget],
    ) -> StatusResponse:
        """Fix findings in the background, marking rows of the named snapshot."""

        async def mark(fixes: Mapping[AuditRowKey, RowFix]) -> None:
            if fixes:
                await patch_snapshot(
                    self._jobs.audit,
                    snapshot_finished_at,
                    collection="results",
                    database=self._database,
                    publisher=self._publisher,
                    patcher=lambda payload: patch_audit_snapshot(payload, fixes),
                )

        audit_context = self._audit_context()
        return StatusResponse.start(
            started=self._jobs.library_gate.start(
                "audit",
                self._jobs.audit_fix,
                lambda context: run_audit_fix(
                    art, themes, context, audit_context=audit_context, mark=mark
                ),
            )
        )
