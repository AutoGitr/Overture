"""Runs started and schedules saved over HTTP."""

lazy import asyncio
lazy from pathlib import Path
lazy from typing import Any

lazy import pytest
lazy from fastapi import FastAPI
lazy from httpx2 import AsyncClient
lazy from sqlmodel.ext.asyncio.session import AsyncSession

lazy from overture.db.session import Database
lazy from overture.domain import JobKind, JobOutcome
lazy from overture.jobs.runner import ManagedJob
lazy from overture.runtime import RuntimeServices
lazy from overture.services.auth.credentials import CSRF_COOKIE, SESSION_COOKIE
lazy from tests.helpers.asset_run_helpers import disable_catalog
lazy from tests.helpers.media_servers import make_item
lazy from tests.helpers.runtime_helpers import finish_run, run_findings, scan_issue


@pytest.fixture
def signed_in(
    async_client: AsyncClient,
    auth_headers: dict[str, str],
    csrf_pair: tuple[str, str],
    session_token: str,
) -> AsyncClient:
    async_client.cookies.set(SESSION_COOKIE, session_token)
    async_client.cookies.set(CSRF_COOKIE, csrf_pair[1])
    async_client.headers.update(auth_headers)
    return async_client


@pytest.mark.parametrize(
    ("kind", "config"),
    [
        ("assets", {"library_ids": ["1:movies"], "art": {}}),
        ("sync", {"mode": "full", "library_ids": ["1:movies"]}),
    ],
)
async def test_a_schedule_is_saved_changed_and_deleted(
    signed_in: AsyncClient, kind: str, config: dict[str, Any]
) -> None:
    path = "/api/schedules"
    body = {
        "kind": kind,
        "name": "Nightly",
        "cron_expression": "0 4 * * *",
        "config": config,
    }

    created = await signed_in.post(path, json=body)
    assert (created.status_code, created.json()["name"]) == (201, "Nightly")
    saved = f"{path}/{created.json()['id']}"
    changed = await signed_in.put(saved, json={**body, "name": "Weekly"})
    assert changed.json()["name"] == "Weekly"
    assert [row["name"] for row in (await signed_in.get(path)).json()] == ["Weekly"]
    assert (await signed_in.delete(saved)).json() == {"status": "deleted"}
    assert (await signed_in.get(path)).json() == []


async def test_an_assets_run_starts_the_jobs_it_asks_for(
    signed_in: AsyncClient, test_app: FastAPI
) -> None:
    runtime: RuntimeServices = test_app.state.runtime
    slot = runtime.jobs[JobKind.ASSETS_ART]
    body: dict[str, Any] = {"library_ids": ["1:movies"], "art": {}}

    async def endless(_job: ManagedJob) -> None:
        await asyncio.Event().wait()

    started = await signed_in.post("/api/assets", json=body)
    await slot.wait_idle()
    slot.start(endless)
    again = await signed_in.post("/api/assets", json=body)

    await slot.shutdown()
    assert started.json() == {"art": "started", "themes": "not_requested"}
    assert again.json()["art"] == "already_running"


async def test_a_catalog_switched_off_does_not_sync(
    signed_in: AsyncClient, db_session: AsyncSession
) -> None:
    await disable_catalog(db_session)

    assert (await signed_in.post("/api/catalog/sync")).json() == {"status": "disabled"}


async def test_a_scans_findings_are_renamed_and_deleted_and_its_result_cleared(
    signed_in: AsyncClient,
    test_app: FastAPI,
    database: Database,
    tmp_path: Path,
) -> None:
    runtime: RuntimeServices = test_app.state.runtime
    async with database.write_session() as session:
        session.add(make_item(id=1, folder_path=str(tmp_path / "Alien")))
    scan = await finish_run(
        runtime.jobs[JobKind.RENAMER],
        database,
        scan_issue("/elsewhere/old.jpg", "/elsewhere/poster.jpg"),
    )

    for action in ("rename", "delete"):
        answer = await signed_in.post(f"/api/renamer/{action}", json=scan.model_dump())
        assert answer.json() == {"status": "ok"}
    [finding] = await run_findings(runtime.jobs[JobKind.RENAMER], database)
    assert finding["rename_error"]
    snapshot = f"/api/job-snapshots/{scan.run_id}"
    assert (await signed_in.delete(snapshot)).json() == {"status": "cleared"}
    assert (await signed_in.delete(snapshot)).status_code == 404


async def test_a_scan_still_going_serves_every_finding_and_line_so_far(
    signed_in: AsyncClient, test_app: FastAPI
) -> None:
    runtime: RuntimeServices = test_app.state.runtime
    slot = runtime.jobs[JobKind.RENAMER]
    reported = asyncio.Event()

    async def scanning(job: ManagedJob) -> None:
        for name in ("one", "two"):
            job.collect(scan_issue(f"/{name}.jpg", "/poster.jpg"))
            await job.report(JobOutcome.CHECKED, name, "1 issue found")
        reported.set()
        await asyncio.Event().wait()

    slot.start(scanning)
    await reported.wait()
    assert slot.job is not None
    run = f"/api/job-snapshots/{{}}/{slot.job.run_id}"

    findings = (await signed_in.get(run.format("results"))).json()["items"]
    lines = (await signed_in.get(run.format("log"))).json()["items"]

    await slot.shutdown()
    assert [finding["current_path"] for finding in findings] == ["/one.jpg", "/two.jpg"]
    assert [line["target"] for line in lines] == ["one", "two"]


async def test_a_job_that_does_not_run_has_nothing_to_stop(
    signed_in: AsyncClient,
) -> None:
    stopped = await signed_in.post("/api/job-snapshots/sync/stop")

    assert stopped.json() == {"status": "not_running"}
