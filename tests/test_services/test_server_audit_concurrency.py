"""Server audit runs targets together but reports them in plan order."""

lazy import asyncio
lazy from dataclasses import replace
lazy from datetime import date
lazy from pathlib import Path
lazy from types import SimpleNamespace
lazy from typing import Any, cast

lazy import pytest

lazy from overture.config import Settings
lazy from overture.db.ledger import FileFacts
lazy from overture.db.session import Database
lazy from overture.domain import ArtType, JobKind, MediaServerState, ServerAsset
lazy from overture.jobs.lifecycle import ManagedJobLifecycle
lazy from overture.media_servers.errors import MediaServerError
lazy from overture.schemas.server_audit import (
    AuditStatus,
    ServerAuditRequest,
    ServerAuditResult,
)
lazy from overture.services.art.collection_art import CollectionArtService
lazy from overture.services.downloads.theme import DownloadThemeHandler
lazy from overture.services.image_workers import ImageWorkers
lazy from overture.services.server_audit import compare as server_audit
lazy from overture.services.server_audit import item_art
lazy from overture.services.server_audit.context import AuditContext
lazy from overture.services.server_audit.work import AuditTarget
lazy from overture.services.storage.assets import AssetStorage
lazy from overture.utils.phash import PHASH_HEX_LENGTH
lazy from tests.publishers import NullEventPublisher
lazy from tests.runtime_helpers import (
    JobProbe,
    NoopProviderRegistry,
    StaticImageClients,
    make_local_assets,
    make_server_copies,
    unused,
)

LIFECYCLE = ManagedJobLifecycle(JobKind.SERVER_AUDIT)


def _audit_context(
    tmp_path: Path,
    *,
    app_config: Settings,
    database: Database,
    image_workers: ImageWorkers,
) -> AuditContext:
    registry = NoopProviderRegistry(SimpleNamespace())
    return AuditContext(
        collection_art=unused(CollectionArtService),
        provider_registry=registry,
        asset_storage=AssetStorage(app_config=app_config),
        local_assets=make_local_assets(
            app_config=app_config, database=database, image_workers=image_workers
        ),
        image_workers=image_workers,
        database=database,
        server_copies=make_server_copies(
            app_config=app_config,
            image_clients=StaticImageClients(),
            config_dir=tmp_path,
            image_workers=image_workers,
        ),
        theme_handler=unused(DownloadThemeHandler),
        publisher=NullEventPublisher(),
    )


async def test_server_audit_reports_overlapping_targets_in_plan_order(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    app_config: Settings,
    database: Database,
) -> None:
    targets = [AuditTarget(item_id, ArtType.POSTER) for item_id in range(1, 6)]
    running = 0
    peak = 0

    async def fake_plan(*_args: object, **_kwargs: object) -> list[AuditTarget]:
        return targets

    async def fake_audit(target: AuditTarget, *_args: object, **_kwargs: object) -> Any:
        nonlocal running, peak
        running += 1
        peak = max(peak, running)
        # Earlier targets take more event-loop turns, so they finish last.
        for _ in range(6 - target.item_id):
            await asyncio.sleep(0)
        running -= 1
        result = ServerAuditResult(
            kind="art",
            item_id=target.item_id,
            art_type=ServerAsset.POSTER,
            status=AuditStatus.PHASH_MISMATCH,
            title=f"Movie {target.item_id}",
            hamming=4,
        )
        return [result]

    monkeypatch.setattr(server_audit, "plan_audit", fake_plan)
    monkeypatch.setattr(server_audit, "audit_item_art", fake_audit)
    probe = JobProbe(lifecycle=LIFECYCLE)

    await server_audit.run_server_audit(
        ServerAuditRequest(),
        probe.context,
        audit_context=_audit_context(
            tmp_path,
            app_config=app_config,
            database=database,
            image_workers=ImageWorkers(app_config.IMAGE_WORKERS),
        ),
        today=date(2026, 1, 1),
    )

    reported = [
        result["item_id"]
        for event, payload in probe.events
        if event.endswith(".progress")
        for result in cast("list[dict[str, Any]]", payload.get("results") or [])
    ]
    assert reported == [1, 2, 3, 4, 5]
    assert peak > 1


async def test_local_fingerprint_reuses_the_record_until_the_file_changes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    app_config: Settings,
    database: Database,
) -> None:
    poster = tmp_path / "poster.jpg"
    poster.write_bytes(b"poster")
    stat = poster.stat()
    recorded = "a" * PHASH_HEX_LENGTH
    known = FileFacts(
        file_hash="hash",
        file_mtime_ns=stat.st_mtime_ns,
        file_size=stat.st_size,
        fingerprint=recorded,
        width=None,
        height=None,
    )
    image_workers = ImageWorkers(app_config.IMAGE_WORKERS)
    computed: list[str] = []

    async def fingerprint(path: str) -> str:
        computed.append(path)
        return "b" * PHASH_HEX_LENGTH

    monkeypatch.setattr(image_workers, "compute_from_file", fingerprint)
    context = _audit_context(
        tmp_path, app_config=app_config, database=database, image_workers=image_workers
    )

    assert (
        await item_art.local_fingerprint(poster, tmp_path, known, context) == recorded
    )
    assert computed == []

    poster.write_bytes(b"a changed poster")

    assert (
        await item_art.local_fingerprint(poster, tmp_path, known, context)
        == "b" * PHASH_HEX_LENGTH
    )
    assert computed == [str(poster)]


async def test_server_audit_fails_at_once_while_the_media_server_is_down(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    app_config: Settings,
    database: Database,
) -> None:
    class DownProvider:
        async def test_connection(self) -> bool:
            return False

    async def unplanned(*_args: object, **_kwargs: object) -> list[AuditTarget]:
        raise AssertionError("A run against a down server must not plan targets")

    monkeypatch.setattr(server_audit, "plan_audit", unplanned)
    context = _audit_context(
        tmp_path,
        app_config=app_config,
        database=database,
        image_workers=ImageWorkers(app_config.IMAGE_WORKERS),
    )
    registry = NoopProviderRegistry(DownProvider())
    registry.get(1).health.record(
        MediaServerState.REJECTED, "check MEDIA_SERVER_PLEX_API_KEY"
    )
    probe = JobProbe(lifecycle=LIFECYCLE)

    await server_audit.run_server_audit(
        ServerAuditRequest(),
        probe.context,
        audit_context=replace(context, provider_registry=registry),
        today=date(2026, 1, 1),
    )

    assert probe.names()[-1].endswith(".failed")
    payload = probe.terminal().payload.model_dump(mode="json")
    assert payload["job"]["error"]["message"] == "check MEDIA_SERVER_PLEX_API_KEY"


async def test_a_target_the_server_fails_to_answer_for_leaves_the_rest_audited(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    app_config: Settings,
    database: Database,
) -> None:
    targets = [AuditTarget(item_id, ArtType.POSTER) for item_id in range(1, 4)]

    async def fake_plan(*_args: object, **_kwargs: object) -> list[AuditTarget]:
        return targets

    async def fake_audit(target: AuditTarget, *_args: object, **_kwargs: object) -> Any:
        if target.item_id == 2:
            # Such as a copy deleted on the server since the last sync.
            raise MediaServerError("Jellyfin returned an unsuccessful response")
        return [
            ServerAuditResult(
                kind="art",
                item_id=target.item_id,
                art_type=ServerAsset.POSTER,
                status=AuditStatus.PHASH_MATCH,
                title=f"Movie {target.item_id}",
            )
        ]

    monkeypatch.setattr(server_audit, "plan_audit", fake_plan)
    monkeypatch.setattr(server_audit, "audit_item_art", fake_audit)
    probe = JobProbe(lifecycle=LIFECYCLE)

    await server_audit.run_server_audit(
        ServerAuditRequest(),
        probe.context,
        audit_context=_audit_context(
            tmp_path,
            app_config=app_config,
            database=database,
            image_workers=ImageWorkers(app_config.IMAGE_WORKERS),
        ),
        today=date(2026, 1, 1),
    )

    assert probe.names()[-1].endswith(".completed")
    payload = probe.terminal().payload.model_dump(mode="json")
    assert payload["done"] == 3
    assert payload["log_targets"] == {"Matched": 2, "Error": 1}
