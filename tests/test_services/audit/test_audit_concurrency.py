"""Audit runs targets together but reports them in plan order."""

lazy import asyncio
lazy from dataclasses import replace
lazy from datetime import date
lazy from typing import Any

lazy import pytest

lazy from overture.db.session import Database
lazy from overture.domain import JobKind, MediaServerState, ServerAsset
lazy from overture.schemas.audit import (
    AuditRequest,
    AuditResult,
    AuditStatus,
)
lazy from overture.services.audit import compare as audit
lazy from overture.services.audit.work import AuditTarget
lazy from tests.helpers.audit_helpers import MakeContext
lazy from tests.helpers.runtime_helpers import (
    JobProbe,
    NoopProviderRegistry,
)


async def test_audit_reports_overlapping_targets_in_plan_order(
    monkeypatch: pytest.MonkeyPatch,
    *,
    database: Database,
    make_context: MakeContext,
) -> None:
    targets = [AuditTarget(ServerAsset.POSTER, item_id) for item_id in range(1, 6)]
    running = 0
    peak = 0

    async def fake_plan(*_args: object, **_kwargs: object) -> list[AuditTarget]:
        return targets

    async def fake_audit(target: AuditTarget, *_args: object, **_kwargs: object) -> Any:
        nonlocal running, peak
        running += 1
        peak = max(peak, running)
        # Earlier targets take more event-loop turns, so they finish last.
        for _ in range(6 - (target.item_id or 0)):
            await asyncio.sleep(0)
        running -= 1
        result = AuditResult(
            kind="art",
            item_id=target.item_id,
            art_type=ServerAsset.POSTER,
            status=AuditStatus.PHASH_MISMATCH,
            title=f"Movie {target.item_id}",
            hamming=4,
        )
        return [result]

    monkeypatch.setattr(audit, "plan_audit", fake_plan)
    monkeypatch.setattr(audit, "audit_target", fake_audit)
    probe = JobProbe(JobKind.AUDIT, database)

    await probe.run(
        audit.run_audit,
        AuditRequest(),
        audit_context=make_context(),
        today=date(2026, 1, 1),
    )

    batches: list[list[dict[str, Any]]] = [
        payload.get("results") or []
        for event, payload in probe.events
        if event.endswith(".progress")
    ]
    reported = [result["item_id"] for batch in batches for result in batch]
    assert reported == [1, 2, 3, 4, 5]
    assert peak > 1


async def test_audit_fails_at_once_while_the_media_server_is_down(
    monkeypatch: pytest.MonkeyPatch,
    *,
    database: Database,
    make_context: MakeContext,
) -> None:
    class DownProvider:
        async def test_connection(self) -> bool:
            return False

    async def unplanned(*_args: object, **_kwargs: object) -> list[AuditTarget]:
        raise AssertionError("A run against a down server must not plan targets")

    monkeypatch.setattr(audit, "plan_audit", unplanned)
    context = make_context()
    registry = NoopProviderRegistry(DownProvider())
    registry.get(1).health.record(
        MediaServerState.REJECTED, "check MEDIA_SERVER_PLEX_API_KEY"
    )
    probe = JobProbe(JobKind.AUDIT, database)

    await probe.run(
        audit.run_audit,
        AuditRequest(),
        audit_context=replace(context, provider_registry=registry),
        today=date(2026, 1, 1),
    )

    assert probe.names()[-1].endswith(".failed")
    payload = probe.terminal().model_dump(mode="json")
    assert payload["error"] == "check MEDIA_SERVER_PLEX_API_KEY"
