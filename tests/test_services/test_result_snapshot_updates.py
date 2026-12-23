"""Server-owned popup result snapshot."""

lazy from datetime import datetime
lazy from pathlib import Path
lazy from typing import Any, override

lazy import pytest
lazy from starlette.testclient import TestClient

lazy from overture.config import Settings
lazy from overture.db.session import Database
lazy from overture.domain import JobKind, ServerAsset
lazy from overture.jobs import results as job_results
lazy from overture.jobs.runner import run_managed_job
lazy from overture.jobs.slot import ManagedBackgroundJob
lazy from overture.jobs.tally import AssetsTally
lazy from overture.schemas.audit import (
    AuditResult,
    AuditStatus,
    AuditThemeDeleteTarget,
    FixAuditRequest,
)
lazy from overture.schemas.base import StrictBaseModel
lazy from overture.schemas.job_snapshots import JobResults
lazy from overture.schemas.renamer import (
    AssetDeleteResult,
    AssetRenameResult,
    DeleteStatus,
    RenameStatus,
)
lazy from overture.services import job_snapshots
lazy from overture.services.audit.fix import (
    PENDING,
    VERIFIED,
    AuditRowKey,
    RowFix,
    patch_audit_row,
)
lazy from overture.services.renamer.service import patch_issue
lazy from overture.utils.errors import ConflictError, NotFoundError
lazy from tests.helpers.publishers import NullEventPublisher
lazy from tests.helpers.runtime_helpers import (
    EARLIER,
    FINISHED,
    FINISHED_TEXT,
    JobProbe,
    NoopBackgroundJobs,
    RecordingPublisher,
    finish_run,
    job_event,
    make_runtime,
)


class _Found(StrictBaseModel):
    current_path: str


class SnapshotBackgroundJobs(NoopBackgroundJobs):
    def __init__(self, slot: ManagedBackgroundJob) -> None:
        super().__init__()
        self.slot = slot

    @override
    def values(self) -> tuple[ManagedBackgroundJob, ...]:
        return (self.slot,)


async def test_clear_snapshot_broadcasts_only_for_matching_terminal_result(
    tmp_path: Path, *, app_config: Settings, database: Database
) -> None:
    events = RecordingPublisher()
    slot = ManagedBackgroundJob(JobKind.RENAMER, events, database=database)
    slot.remember(
        "renamer.completed",
        job_event("renamer.completed", {"finished_at": FINISHED}),
    )
    runtime = make_runtime(
        config_dir=tmp_path,
        background_jobs=SnapshotBackgroundJobs(slot),
        events=events,
        app_config=app_config,
        database=database,
    )

    stale = await runtime.job_snapshots().clear(JobKind.RENAMER, EARLIER)
    cleared = await runtime.job_snapshots().clear(JobKind.RENAMER, FINISHED)

    assert stale.status == "stale"
    assert cleared.status == "cleared"
    assert events.events == [
        (
            "job.snapshot.cleared",
            {"kind": JobKind.RENAMER, "finished_at": FINISHED_TEXT},
        )
    ]


def test_a_scan_finding_keeps_what_was_done_with_its_file() -> None:
    outcomes = {
        "/renamed.jpg": AssetRenameResult(
            current_path="/renamed.jpg", status=RenameStatus.RENAMED
        ),
        "/failed.jpg": AssetRenameResult(
            current_path="/failed.jpg", status=RenameStatus.ERROR, reason="failed"
        ),
        "/taken.jpg": AssetRenameResult(
            current_path="/taken.jpg", status=RenameStatus.CONFLICT
        ),
        "/deleted.jpg": AssetDeleteResult(
            current_path="/deleted.jpg", status=DeleteStatus.DELETED
        ),
    }
    issues = [{"current_path": path} for path in (*outcomes, "/untouched.jpg")]

    for issue in issues:
        patch_issue(issue, outcomes)

    assert issues == [
        {"current_path": "/renamed.jpg", "rename_error": None, "renamed": True},
        {"current_path": "/failed.jpg", "rename_error": "failed"},
        {"current_path": "/taken.jpg", "conflict": True},
        {"current_path": "/deleted.jpg", "rename_error": None, "deleted": True},
        {"current_path": "/untouched.jpg"},
    ]


def test_an_audit_finding_keeps_the_outcome_of_its_fix() -> None:
    poster = {"kind": "art", "item_id": 1, "art_type": "poster"}
    background = {
        "kind": "art",
        "item_id": 1,
        "art_type": "background",
        "refresh_error": "Still differs after refresh: d=9",
    }
    theme = {
        "kind": "theme",
        "item_id": 2,
        "server_item_id": "server-2",
        "theme_id": "theme-2",
    }
    other = {"kind": "art", "item_id": 3, "art_type": "poster"}
    fixes: dict[AuditRowKey, RowFix] = {
        ("art", 1, None, "poster", None): VERIFIED,
        ("art", 1, None, "background", None): PENDING,
        ("theme", 2, "server-2", "theme-2", None): RowFix(
            error="GET /?X-Plex-Token=hunter2 failed"
        ),
    }

    patched = [dict(row) for row in (poster, background, theme, other)]
    for row in patched:
        patch_audit_row(row, fixes)

    assert patched == [
        {**poster, "refresh_error": None, "refreshed": True},
        {**background, "refresh_error": None},
        {**theme, "refresh_error": "GET /?X-Plex-Token=[REDACTED] failed"},
        other,
    ]


async def test_audit_rejects_destructive_targets_not_in_the_snapshot(
    tmp_path: Path, *, app_config: Settings, database: Database
) -> None:
    events = NullEventPublisher()
    runtime = make_runtime(
        config_dir=tmp_path, events=events, app_config=app_config, database=database
    )
    await finish_run(
        runtime.background_jobs.audit,
        database,
        AuditResult(
            kind="theme",
            item_id=1,
            art_type=ServerAsset.THEME,
            status=AuditStatus.THEME_MISMATCH,
            title="Movie",
            server_item_id="server-1",
            theme_id="theme-1",
        ),
    )

    with pytest.raises(ConflictError):
        await runtime.audit.fix(
            FixAuditRequest(
                snapshot_finished_at=FINISHED,
                themes=[
                    AuditThemeDeleteTarget(
                        server_id=1,
                        item_id=2,
                        server_item_id="forged-server",
                        theme_id="forged-theme",
                    )
                ],
            ),
        )


async def _persisted_run(database: Database, count: int) -> ManagedBackgroundJob:
    """A finished scan whose findings are stored with its run."""
    ended = job_event(
        "renamer.completed",
        {"finished_at": FINISHED, "run_id": "run-1", "results_total": count},
    )
    await job_results.persist(
        database,
        "renamer.completed",
        ended,
        results=[_Found(current_path=f"/media/{index}.jpg") for index in range(count)],
    )
    slot = ManagedBackgroundJob(
        JobKind.RENAMER, NullEventPublisher(), database=database
    )
    slot.remember("renamer.completed", ended)
    return slot


def _path(row: dict[str, Any]) -> str:
    return str(row["current_path"])


async def test_findings_are_required_of_the_run_shown(database: Database) -> None:
    slot = await _persisted_run(database, 5)

    async def require(finished_at: datetime, requested: set[str]) -> None:
        await job_snapshots.require_findings(
            slot,
            finished_at,
            requested,
            key=_path,
            database=database,
            stale_message="stale",
        )

    await require(FINISHED, {"/media/0.jpg", "/media/4.jpg"})
    for finished_at, requested in (
        (FINISHED, {"/media/0.jpg", "/media/forged.jpg"}),
        (EARLIER, {"/media/0.jpg"}),
    ):
        with pytest.raises(ConflictError, match=r"^stale$"):
            await require(finished_at, requested)


async def test_findings_replaced_while_they_are_read_are_refused(
    monkeypatch: pytest.MonkeyPatch, database: Database
) -> None:
    slot = await _persisted_run(database, 1)
    read = job_results.results

    async def replaced(database: Database, run_id: str) -> JobResults:
        found = await read(database, run_id)
        slot.clear_final_snapshot(FINISHED)
        return found

    monkeypatch.setattr(job_results, "results", replaced)

    with pytest.raises(ConflictError, match="Scan again"):
        await job_snapshots.require_findings(
            slot,
            FINISHED,
            {"/media/0.jpg"},
            key=_path,
            database=database,
            stale_message="Scan again",
        )


async def test_a_patch_rewrites_the_findings_of_every_page_and_tells_clients(
    monkeypatch: pytest.MonkeyPatch, database: Database
) -> None:
    monkeypatch.setattr(job_snapshots, "PAGE_SIZE", 2)
    slot = await _persisted_run(database, 5)
    events = RecordingPublisher()
    renamed = {"/media/1.jpg", "/media/3.jpg"}

    def mark(row: dict[str, Any]) -> None:
        if _path(row) in renamed:
            row["renamed"] = True

    for finished_at in (FINISHED, EARLIER):
        await job_snapshots.patch_findings(
            slot, finished_at, mark, database=database, publisher=events
        )

    stored = await job_results.results(database, "run-1")
    assert {_path(row) for row in stored.items if row.get("renamed")} == renamed
    [(event, payload)] = events.events
    assert event == "renamer.completed"
    assert (payload["run_id"], payload["results_total"]) == ("run-1", 5)


async def test_a_run_cleared_while_its_findings_change_is_not_announced(
    database: Database,
) -> None:
    slot = await _persisted_run(database, 1)
    events = RecordingPublisher()

    def clear(_row: dict[str, Any]) -> None:
        slot.clear_final_snapshot(FINISHED)

    await job_snapshots.patch_findings(
        slot, FINISHED, clear, database=database, publisher=events
    )

    assert events.events == []


async def test_clearing_a_stored_snapshot_retires_its_findings(
    tmp_path: Path, *, app_config: Settings, database: Database
) -> None:
    slot = await _persisted_run(database, 1)
    runtime = make_runtime(
        config_dir=tmp_path,
        background_jobs=SnapshotBackgroundJobs(slot),
        events=RecordingPublisher(),
        app_config=app_config,
        database=database,
    )

    cleared = await runtime.job_snapshots().clear(JobKind.RENAMER, FINISHED)

    assert cleared.status == "cleared"
    with pytest.raises(NotFoundError):
        await job_results.results(database, "run-1")


def test_only_result_views_can_be_cleared(
    authenticated_client: TestClient, auth_headers: dict[str, str]
) -> None:
    response = authenticated_client.delete(
        "/api/job-snapshots/backup?finished_at=finish", headers=auth_headers
    )

    assert response.status_code == 422
    assert response.json()["detail"][0]["msg"].endswith(
        "Backup results cannot be cleared"
    )


@pytest.mark.parametrize("restarted", [False, True])
async def test_clearing_theme_results_survives_a_restart(
    tmp_path: Path, restarted: bool, *, app_config: Settings, database: Database
) -> None:
    probe = JobProbe(JobKind.ASSETS_THEMES, database)
    async with run_managed_job(probe.context, AssetsTally()) as job:
        await job.started()
        await job.planned(1)
    terminal = probe.terminal()
    event = terminal.event
    payload = terminal.payload.model_dump(mode="json")
    if restarted:
        run = (await job_results.latest_runs(database))[JobKind.ASSETS_THEMES]
        event, payload = run.event, run.summary
    slot = ManagedBackgroundJob(
        JobKind.ASSETS_THEMES, NullEventPublisher(), database=database
    )
    snapshot = job_event(event, payload)
    assert snapshot.finished_at is not None
    slot.remember(event, snapshot)
    runtime = make_runtime(
        config_dir=tmp_path,
        background_jobs=SnapshotBackgroundJobs(slot),
        events=RecordingPublisher(),
        app_config=app_config,
        database=database,
    )

    cleared = await runtime.job_snapshots().clear(
        JobKind.ASSETS_THEMES, snapshot.finished_at
    )

    assert cleared.status == "cleared"
    assert JobKind.ASSETS_THEMES not in await job_results.latest_runs(database)
