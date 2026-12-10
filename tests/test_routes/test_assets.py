"""Assets route background job gate behavior."""

lazy from typing import override

lazy from overture.config import Settings
lazy from overture.db.session import Database
lazy from overture.domain import (
    CURRENT_SELECTION,
    ArtRunSource,
    ArtType,
    RecentUnit,
    ThemeRunSource,
)
lazy from overture.routers import assets
lazy from overture.schemas.asset_runs import (
    AssetsArtConfig,
    AssetsRequest,
    AssetsRunResponse,
    AssetsScheduleWrite,
    AssetsStopRequest,
    AssetsThemeConfig,
)
lazy from overture.schemas.common import Status, StatusResponse
lazy from tests.runtime_helpers import NoopAssets, RecordingSchedules


async def test_assets_start_reports_per_asset_status(
    *, app_config: Settings, database: Database
) -> None:
    class FakeAssetsSchedules(NoopAssets):
        @override
        def start_run(self, params: AssetsRequest) -> AssetsRunResponse:
            return AssetsRunResponse(
                art="started",
                themes="already_running",
            )

    service = FakeAssetsSchedules(app_config=app_config)

    response = await assets.start_assets(
        AssetsRequest(
            library_ids=["1:movies"],
            art=AssetsArtConfig(),
            themes=AssetsThemeConfig(),
        ),
        service,
    )

    assert response.art == "started"
    assert response.themes == "already_running"


async def test_assets_stop_requests_all_asset_jobs(
    *, app_config: Settings, database: Database
) -> None:
    bodies: list[AssetsStopRequest] = []

    class FakeAssetsSchedules(NoopAssets):
        @override
        def stop_run(self, params: AssetsStopRequest) -> StatusResponse:
            bodies.append(params)
            return StatusResponse(status=Status.STOPPING)

    service = FakeAssetsSchedules(app_config=app_config)

    assert (await assets.stop_assets(service)).status == Status.STOPPING
    # Without a body every asset job is asked to stop.
    assert bodies == [AssetsStopRequest(art=True, themes=True)]


async def test_assets_stop_forwards_selected_asset_jobs(
    *, app_config: Settings, database: Database
) -> None:
    bodies: list[AssetsStopRequest] = []

    class FakeAssetsSchedules(NoopAssets):
        @override
        def stop_run(self, params: AssetsStopRequest) -> StatusResponse:
            bodies.append(params)
            return StatusResponse(status=Status.STOPPING)

    service = FakeAssetsSchedules(app_config=app_config)

    response = await assets.stop_assets(
        service,
        AssetsStopRequest(art=True, themes=False),
    )

    assert response.status == Status.STOPPING
    assert bodies == [AssetsStopRequest(art=True, themes=False)]


def _assets_body() -> AssetsScheduleWrite:
    return AssetsScheduleWrite(
        name="Nightly assets",
        enabled=True,
        cron_expression="0 3 * * *",
        config=AssetsRequest(
            library_ids=["1:1"],
            skip_recent_val=1,
            skip_recent_unit=RecentUnit.DAYS,
            art=AssetsArtConfig(
                art_types=[ArtType.POSTER],
                source_order=[CURRENT_SELECTION, ArtRunSource.LOCAL_ART_MATCHING],
            ),
            themes=AssetsThemeConfig(
                source_order=[CURRENT_SELECTION, ThemeRunSource.YOUTUBE_SEARCH]
            ),
        ),
    )


async def test_assets_schedule_routes_delegate(
    *, app_config: Settings, database: Database
) -> None:
    service = NoopAssets(app_config=app_config)
    schedules = RecordingSchedules(app_config=app_config)
    service.schedules = schedules
    body = _assets_body()

    assert await assets.list_assets_schedules(service) == []
    await assets.create_assets_schedule(body, service)
    await assets.update_assets_schedule(1, body, service)
    assert (await assets.run_assets_schedule(1, service)).status == "queued"
    assert (await assets.delete_assets_schedule(1, service)).status == "deleted"

    assert schedules.calls == [
        ("list", None),
        ("create", ("Nightly assets", body.config)),
        ("update", (1, "Nightly assets", body.config)),
        ("run", 1),
        ("delete", 1),
    ]
