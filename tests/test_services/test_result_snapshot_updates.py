"""Server-owned popup result snapshot."""

lazy from datetime import UTC, datetime
lazy from pathlib import Path
lazy from typing import Any, override

lazy import pytest
lazy from starlette.testclient import TestClient

lazy from overture.config import Settings
lazy from overture.db.session import Database
lazy from overture.domain import JobKind
lazy from overture.jobs import results as job_results
lazy from overture.jobs.lifecycle import ManagedJobLifecycle
lazy from overture.jobs.runner import run_managed_job
lazy from overture.jobs.slot import ManagedBackgroundJob
lazy from overture.jobs.tally import AssetsTally
lazy from overture.schemas.audit import (
    AuditThemeDeleteTarget,
    FixAuditRequest,
)
lazy from overture.schemas.base import StrictBaseModel
lazy from overture.schemas.renamer import AssetRenameResult, RenameStatus
lazy from overture.services import job_snapshots
lazy from overture.services.audit.fix import (
    PENDING,
    VERIFIED,
    RowFix,
    patch_audit_snapshot,
)
lazy from overture.services.renamer.service import patch_rename_snapshot
lazy from overture.utils.errors import ConflictError, NotFoundError
lazy from tests.helpers.publishers import NullEventPublisher
lazy from tests.helpers.runtime_helpers import (
    EARLIER,
    FINISHED,
    FINISHED_TEXT,
    JobProbe,
    NoopBackgroundJobs,
    RecordingPublisher,
    job_event,
    make_runtime,
)

SCAN_LIFECYCLE = ManagedJobLifecycle(JobKind.RENAMER)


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
    slot = ManagedBackgroundJob(SCAN_LIFECYCLE, events, database=database)
    slot.save_snapshot(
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


def test_asset_rename_snapshot_keeps_successful_rows_marked() -> None:
    payload = {
        "issues": [
            {"current_path": "/media/cover.jpg", "conflict": False},
            {"current_path": "/media/fanart.jpg", "conflict": False},
        ]
    }

    patched = patch_rename_snapshot(
        payload,
        [
            AssetRenameResult(
                current_path="/media/cover.jpg", status=RenameStatus.RENAMED
            ),
            AssetRenameResult(
                current_path="/media/fanart.jpg",
                status=RenameStatus.ERROR,
                reason="failed",
            ),
        ],
    )

    assert patched["issues"] == [
        {"current_path": "/media/cover.jpg", "conflict": False, "renamed": True},
        {
            "current_path": "/media/fanart.jpg",
            "conflict": False,
            "rename_error": "failed",
        },
    ]


def test_audit_snapshot_marks_fix_outcomes_on_their_rows() -> None:
    payload = {
        "results": [
            {"kind": "art", "item_id": 1, "art_type": "poster"},
            {
                "kind": "art",
                "item_id": 1,
                "art_type": "background",
                "refresh_error": "Still differs after refresh: d=9",
            },
            {
                "kind": "theme",
                "item_id": 2,
                "server_item_id": "server-2",
                "theme_id": "theme-2",
            },
            {"kind": "art", "item_id": 3, "art_type": "poster"},
        ]
    }

    patched = patch_audit_snapshot(
        payload,
        {
            ("art", 1, None, "poster", None): VERIFIED,
            ("art", 1, None, "background", None): PENDING,
            ("theme", 2, "server-2", "theme-2", None): RowFix(error="Item not found"),
        },
    )

    assert patched["results"] == [
        {"kind": "art", "item_id": 1, "art_type": "poster", "refreshed": True},
        {"kind": "art", "item_id": 1, "art_type": "background"},
        {
            "kind": "theme",
            "item_id": 2,
            "server_item_id": "server-2",
            "theme_id": "theme-2",
            "refresh_error": "Item not found",
        },
        {"kind": "art", "item_id": 3, "art_type": "poster"},
    ]


async def test_audit_rejects_destructive_targets_not_in_the_snapshot(
    tmp_path: Path, *, app_config: Settings, database: Database
) -> None:
    events = NullEventPublisher()
    runtime = make_runtime(
        config_dir=tmp_path, events=events, app_config=app_config, database=database
    )
    runtime.background_jobs.audit.save_snapshot(
        "audit.completed",
        job_event(
            "audit.completed",
            {
                "finished_at": FINISHED,
                "results": [
                    {
                        "kind": "theme",
                        "item_id": 1,
                        "art_type": "theme",
                        "status": "theme_mismatch",
                        "title": "Movie",
                        "server_item_id": "server-1",
                        "theme_id": "theme-1",
                    }
                ],
            },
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
    await job_results.persist(
        database,
        run_id="run-1",
        kind=JobKind.RENAMER,
        started_at=datetime(2026, 1, 1, tzinfo=UTC),
        event="renamer.completed",
        summary={"finished_at": "2026-01-01T00:05:00+00:00"},
        results=[_Found(current_path=f"/media/{index}.jpg") for index in range(count)],
        log=[],
    )
    slot = ManagedBackgroundJob(SCAN_LIFECYCLE, NullEventPublisher(), database=database)
    slot.save_snapshot(
        "renamer.completed",
        job_event(
            "renamer.completed",
            {"finished_at": FINISHED, "run_id": "run-1", "results_total": count},
        ),
    )
    return slot


def _path(row: dict[str, Any]) -> str:
    return str(row["current_path"])


async def test_snapshot_keys_are_found_among_every_stored_finding(
    monkeypatch: pytest.MonkeyPatch, database: Database
) -> None:
    monkeypatch.setattr(job_snapshots, "PAGE_SIZE", 2)
    slot = await _persisted_run(database, 5)

    await job_snapshots.require_snapshot_keys(
        slot,
        FINISHED,
        collection="issues",
        database=database,
        requested={"/media/0.jpg", "/media/4.jpg"},
        row_key=_path,
        stale_message="stale",
    )

    for finished_at, requested in (
        (FINISHED, {"/media/0.jpg", "/media/forged.jpg"}),
        (EARLIER, {"/media/0.jpg"}),
    ):
        with pytest.raises(ConflictError, match=r"^stale$"):
            await job_snapshots.require_snapshot_keys(
                slot,
                finished_at,
                collection="issues",
                database=database,
                requested=requested,
                row_key=_path,
                stale_message="stale",
            )


async def test_snapshot_patch_rewrites_changed_rows_of_every_page(
    monkeypatch: pytest.MonkeyPatch, database: Database
) -> None:
    monkeypatch.setattr(job_snapshots, "PAGE_SIZE", 2)
    slot = await _persisted_run(database, 5)
    events = RecordingPublisher()

    def mark_odd(payload: dict[str, Any]) -> dict[str, Any]:
        return {
            "issues": [
                {**row, "renamed": True}
                if int(_path(row).removeprefix("/media/").removesuffix(".jpg")) % 2
                else row
                for row in payload["issues"]
            ]
        }

    await job_snapshots.patch_snapshot(
        slot,
        FINISHED,
        collection="issues",
        patcher=mark_odd,
        database=database,
        publisher=events,
    )
    await job_snapshots.patch_snapshot(
        slot,
        EARLIER,
        collection="issues",
        patcher=mark_odd,
        database=database,
        publisher=events,
    )

    stored = await job_results.results(database, "run-1")
    assert [row.get("renamed", False) for row in stored.items] == [
        False,
        True,
        False,
        True,
        False,
    ]
    [(event, payload)] = events.events
    assert event == "renamer.completed"
    assert {key: value for key, value in payload.items() if value is not None} == {
        "finished_at": FINISHED_TEXT,
        "run_id": "run-1",
        "results_total": 5,
    }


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
    probe = JobProbe(lifecycle=ManagedJobLifecycle(JobKind.ASSETS_THEMES))
    async with run_managed_job(probe.context, AssetsTally(), database=database) as job:
        await job.started()
        await job.planned(1)
    terminal = probe.terminal()
    event = terminal.event
    payload = terminal.payload.model_dump(mode="json")
    if restarted:
        run = (await job_results.latest_runs(database))[JobKind.ASSETS_THEMES]
        event, payload = run.event, run.summary
    slot = ManagedBackgroundJob(
        probe.context.lifecycle, NullEventPublisher(), database=database
    )
    snapshot = job_event(event, payload)
    assert snapshot.finished_at is not None
    slot.save_snapshot(event, snapshot)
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


async def test_a_result_without_the_rows_acted_on_is_refused(
    database: Database,
) -> None:
    slot = ManagedBackgroundJob(SCAN_LIFECYCLE, NullEventPublisher(), database=database)
    slot.save_snapshot(
        "renamer.completed", job_event("renamer.completed", {"finished_at": FINISHED})
    )

    async def require(finished_at: datetime) -> None:
        await job_snapshots.require_snapshot_keys(
            slot,
            finished_at,
            collection="issues",
            database=database,
            requested=["/media/cover.jpg"],
            row_key=lambda row: row["current_path"],
            stale_message="Scan again",
        )

    for finished_at in (FINISHED, EARLIER):
        with pytest.raises(ConflictError, match="Scan again"):
            await require(finished_at)
