"""Live progress payload coverage for large scan operations."""

lazy from collections.abc import Iterator
lazy from datetime import date
lazy from pathlib import Path
lazy from types import SimpleNamespace
lazy from typing import Any, cast

lazy import pytest

lazy from overture.config import Settings
lazy from overture.db.session import Database
lazy from overture.domain import ArtType, JobKind, ServerAsset
lazy from overture.schemas.audit import (
    AuditRequest,
    AuditResult,
    AuditStatus,
)
lazy from overture.schemas.renamer import AssetIssue, ScanRequest
lazy from overture.services.art.collection_art import CollectionArtService
lazy from overture.services.audit import compare as audit
lazy from overture.services.audit.context import AuditContext
lazy from overture.services.audit.work import AuditTarget
lazy from overture.services.downloads.theme import DownloadThemeHandler
lazy from overture.services.image_workers import ImageWorkers
lazy from overture.services.renamer import scan as renamer
lazy from overture.services.storage.assets import AssetStorage
lazy from tests.helpers.asset_run_helpers import Context, as_job_context
lazy from tests.helpers.publishers import NullEventPublisher
lazy from tests.helpers.runtime_helpers import (
    NoopProviderRegistry,
    StaticImageClients,
    make_local_assets,
    make_server_copies,
    unused,
)


def _issue(path: str) -> AssetIssue:
    return AssetIssue(
        folder="/media/Movie",
        current_path=path,
        current_filename=Path(path).name,
        suggested_path="/media/Movie/poster.jpg",
        suggested_filename="poster.jpg",
        type=ServerAsset.POSTER,
        conflict=False,
        width=1000,
        height=1500,
        potential_false_positive=False,
    )


async def test_renamer_streams_new_issues_and_terminal_counts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    app_config: Settings,
    database: Database,
) -> None:
    issue = _issue("/media/Movie/cover.jpg")

    def fake_build_scan_work(
        _movie_folders: list[str], _show_folders: list[str], _database: Path
    ) -> int:
        return 1

    def fake_scan_work_batch(_database: Path, offset: int) -> list[tuple[Path, str]]:
        return [(Path("/media/Movie"), "movie")] if offset == 0 else []

    def fake_scan_media_folder(
        _folder: Path, _media_type: str, _art_types: list[str], **_: object
    ) -> list[AssetIssue]:
        return [issue]

    monkeypatch.setattr(renamer, "build_scan_work", fake_build_scan_work)
    monkeypatch.setattr(renamer, "scan_work_batch", fake_scan_work_batch)
    monkeypatch.setattr(renamer, "scan_media_folder", fake_scan_media_folder)

    context = Context(JobKind.RENAMER)
    await renamer.run_scan(
        ScanRequest(),
        as_job_context(context),
        app_config=app_config,
        local_assets=make_local_assets(
            app_config=app_config,
            database=database,
            asset_storage=AssetStorage(app_config=app_config),
        ),
        database=database,
        config_dir=tmp_path,
    )

    progress = context.events[-2][1]
    completed = context.events[-1][1]
    assert progress["issues"] == [issue.model_dump(mode="json")]
    assert completed["done"] == 1
    assert completed["total"] == 1
    assert completed["issues_found"] == 1


async def test_renamer_batches_many_issues_in_one_folder(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    app_config: Settings,
    database: Database,
) -> None:
    def fake_build_scan_work(
        _movie_folders: list[str], _show_folders: list[str], _database: Path
    ) -> int:
        return 1

    def fake_scan_work_batch(_database: Path, offset: int) -> list[tuple[Path, str]]:
        return [(Path("/media/Movie"), "movie")] if offset == 0 else []

    def fake_scan_media_folder(
        _folder: Path, _media_type: str, _art_types: list[str], **_: object
    ) -> Iterator[AssetIssue]:
        for index in range(250):
            yield _issue(f"/media/Movie/{index}.jpg")

    monkeypatch.setattr(renamer, "build_scan_work", fake_build_scan_work)
    monkeypatch.setattr(renamer, "scan_work_batch", fake_scan_work_batch)
    monkeypatch.setattr(renamer, "scan_media_folder", fake_scan_media_folder)

    context = Context(JobKind.RENAMER)
    await renamer.run_scan(
        ScanRequest(),
        as_job_context(context),
        app_config=app_config,
        local_assets=make_local_assets(
            app_config=app_config,
            database=database,
            asset_storage=AssetStorage(app_config=app_config),
        ),
        database=database,
        config_dir=tmp_path,
    )
    progress = [payload for event, payload in context.events if event == "progress"]
    batches = [
        cast("list[dict[str, Any]]", payload["issues"])
        for payload in progress
        if payload.get("issues")
    ]
    assert [len(batch) for batch in batches] == [100, 100, 50]
    assert context.events[-1][1]["issues_found"] == 250


async def test_audit_streams_actionable_results_and_terminal_counts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    app_config: Settings,
    database: Database,
) -> None:
    result = AuditResult(
        kind="art",
        item_id=1,
        art_type=ServerAsset.POSTER,
        status=AuditStatus.PHASH_MISMATCH,
        title="Movie",
        hamming=4,
    )

    async def fake_plan(*_args: object, **_kwargs: object) -> list[AuditTarget]:
        return [AuditTarget(1, ArtType.POSTER)]

    async def fake_audit(*_args: object, **_kwargs: object) -> list[AuditResult]:
        return [result]

    monkeypatch.setattr(audit, "plan_audit", fake_plan)
    monkeypatch.setattr(audit, "audit_item_art", fake_audit)

    context = Context(JobKind.AUDIT)
    registry = NoopProviderRegistry(SimpleNamespace())
    audit_context = AuditContext(
        collection_art=unused(CollectionArtService),
        provider_registry=registry,
        asset_storage=AssetStorage(app_config=app_config),
        local_assets=make_local_assets(app_config=app_config, database=database),
        image_workers=ImageWorkers(app_config.IMAGE_WORKERS),
        database=database,
        server_copies=make_server_copies(
            app_config=app_config,
            image_clients=StaticImageClients(),
            config_dir=tmp_path,
            image_workers=ImageWorkers(app_config.IMAGE_WORKERS),
        ),
        theme_handler=unused(DownloadThemeHandler),
        publisher=NullEventPublisher(),
    )
    await audit.run_audit(
        AuditRequest(),
        as_job_context(context),
        audit_context=audit_context,
        today=date(2026, 1, 1),
    )

    planned = context.events[1][1]
    progress = context.events[-2][1]
    completed = context.events[-1][1]
    assert planned["total"] == 1
    assert planned["done"] == 0
    assert progress["results"] == [result.model_dump(mode="json")]
    assert completed["done"] == 1
    assert completed["total"] == 1
    assert completed["results_found"] == 1
