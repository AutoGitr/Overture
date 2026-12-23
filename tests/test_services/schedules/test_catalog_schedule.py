"""Catalog and schedule helper coverage."""

lazy import asyncio
lazy from collections.abc import AsyncGenerator
lazy from contextlib import asynccontextmanager
lazy from datetime import UTC, datetime
lazy from pathlib import Path
lazy from typing import override

lazy import pytest
lazy from sqlmodel.ext.asyncio.session import AsyncSession

lazy import overture.services.catalog.service as service_module
lazy from overture.config import Settings
lazy from overture.db.ledger import read_asset
lazy from overture.db.models.catalog import CatalogItem
lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.models.settings import SETTINGS_ROW_ID, AppSettings
lazy from overture.db.session import Database
lazy from overture.domain import ArtType, AssetStatus, MediaType, ServerAsset
lazy from overture.jobs.runner import JobContext
lazy from overture.schemas.art import ArtCandidate
lazy from overture.schemas.catalog import CatalogSyncStats
lazy from overture.services.catalog.lookup import (
    build_candidate,
)
lazy from overture.services.catalog.remote import (
    CATALOG_URL,
    OVERTUREDB_REPO_URL,
)
lazy from overture.services.catalog.service import CatalogService
lazy from overture.services.needs import AssetNeeds
lazy from overture.services.schedules.scheduler import (
    ScheduledJobInfo,
    SchedulerService,
)
lazy from overture.services.schedules.store import (
    BackupPayload,
    CatalogPayload,
    Schedule,
    ScheduleSpec,
)
lazy from overture.utils.cron import validate_cron_expression
lazy from tests.helpers.publishers import NullEventPublisher
lazy from tests.helpers.runtime_helpers import NoopProviderRegistry, database_for


class TestCatalogHelper:
    async def test_set_enabled_returns_scheduler_next_run(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        *,
        app_config: Settings,
    ) -> None:
        class _Session:
            def in_transaction(self) -> bool:
                return False

            async def commit(self) -> None:
                pass

            async def rollback(self) -> None:
                pass

        @asynccontextmanager
        async def session_factory() -> AsyncGenerator[_Session]:
            yield _Session()

        async def fake_save(
            _session: AsyncSession,
            _spec: ScheduleSpec[CatalogPayload],
            *,
            enabled: bool,
            **_kwargs: object,
        ) -> Schedule[CatalogPayload]:
            return Schedule(
                enabled=enabled,
                cron_expression="0 3 * * *",
                payload=CatalogPayload(),
                updated_at=None,
            )

        database = database_for(session_factory)
        needs = AssetNeeds(
            database=database,
            provider_registry=NoopProviderRegistry(),
        )
        service = CatalogService(
            app_version="1.0.0",
            scheduler=SchedulerService(app_config=app_config),
            publisher=NullEventPublisher(),
            app_config=app_config,
            database=database,
            config_dir=tmp_path,
            needs=needs,
        )
        monkeypatch.setattr(service_module, "save_schedule", fake_save)

        def fake_schedule_job(_schedule: object) -> None:
            return None

        monkeypatch.setattr(service, "_schedule_job", fake_schedule_job)

        def job_info(_job_id: str) -> ScheduledJobInfo:
            return ScheduledJobInfo(
                enabled=True, next_run=datetime(2026, 6, 1, 3, tzinfo=UTC)
            )

        monkeypatch.setattr(service.scheduler, "job_info", job_info)

        async def noop_apply() -> None:
            return None

        monkeypatch.setattr(needs, "apply_all", noop_apply)

        status = await service.set_enabled(enabled=True)

        assert status.next_run == datetime(2026, 6, 1, 3, tzinfo=UTC)

    async def test_set_enabled_updates_asset_needs_and_broadcasts(
        self, tmp_path: Path, *, app_config: Settings, database: Database
    ) -> None:
        events: list[tuple[str, object]] = []

        class RecordingPublisher(NullEventPublisher):
            @override
            async def broadcast(
                self,
                event: str,
                payload: object = None,
                *,
                before_publish: object = None,
            ) -> None:
                events.append((event, payload))

        async with database.write_session() as session:
            session.add(AppSettings(id=SETTINGS_ROW_ID, overturedb_no_theme=True))
            session.add(
                MediaItem(
                    id=1,
                    media_type=MediaType.MOVIE,
                    title="Arrival",
                    tmdb_id=329865,
                )
            )
            session.add(
                CatalogItem(
                    media_type=MediaType.MOVIE,
                    title="Arrival",
                    tmdb_id=329865,
                    no_theme=True,
                )
            )

        service = CatalogService(
            app_version="1.0.0",
            scheduler=SchedulerService(app_config=app_config),
            publisher=RecordingPublisher(),
            app_config=app_config,
            database=database,
            config_dir=tmp_path,
            needs=AssetNeeds(
                database=database,
                provider_registry=NoopProviderRegistry(),
            ),
        )
        try:
            disabled = await service.set_enabled(enabled=False)
            assert disabled.enabled is False
            async with database.read_session() as session:
                item = await session.get(MediaItem, 1)
                assert item is not None
                theme = read_asset(item, ServerAsset.THEME)
                assert (theme.needed, theme.status) == (True, AssetStatus.MISSING)

            enabled = await service.set_enabled(enabled=True)
            assert enabled.enabled is True
            async with database.read_session() as session:
                item = await session.get(MediaItem, 1)
                assert item is not None
                theme = read_asset(item, ServerAsset.THEME)
                assert (theme.needed, theme.status) == (False, AssetStatus.COMPLETE)
            assert [name for name, _ in events] == [
                "catalog.updated",
                "catalog.updated",
            ]
        finally:
            await service.stop()

    def test_candidate_shape_and_status_projection(
        self, tmp_path: Path, *, app_config: Settings, database: Database
    ) -> None:
        assert build_candidate(None, ArtType.POSTER) is None
        assert build_candidate(
            "https://theposterdb.com/api/assets/1", ArtType.POSTER
        ) == ArtCandidate(
            url="https://theposterdb.com/api/assets/1",
            source="tpdb",
            title="OvertureDB",
            art_type=ArtType.POSTER,
        )

        service = CatalogService(
            app_version="1.0.0",
            scheduler=SchedulerService(app_config=app_config),
            publisher=NullEventPublisher(),
            app_config=app_config,
            database=database,
            config_dir=tmp_path,
            needs=AssetNeeds(
                database=database,
                provider_registry=NoopProviderRegistry(),
            ),
        )
        try:
            status = service.status_from_schedule(
                Schedule(
                    enabled=True,
                    cron_expression="0 0 * * *",
                    payload=CatalogPayload(
                        last_synced_at=datetime(2026, 1, 1, tzinfo=UTC),
                        last_status="success",
                        last_stats=CatalogSyncStats(items=4),
                    ),
                    updated_at=None,
                )
            )
        finally:
            asyncio.run(service.stop())

        assert status.enabled is True
        assert status.repo_url == OVERTUREDB_REPO_URL
        assert status.catalog_url == CATALOG_URL
        assert status.last_stats == CatalogSyncStats(items=4)


class TestScheduleHelper:
    def test_validate_cron_expression_normalises_whitespace(self) -> None:
        assert validate_cron_expression("  0   3  *  *  *  ") == "0 3 * * *"

    def test_validate_cron_expression_rejects_invalid_or_empty_values(self) -> None:
        for expression in ("", "not cron", "* * *", "* * * * * *"):
            with pytest.raises(ValueError, match=r"cron_expression"):
                validate_cron_expression(expression)

    def test_payload_models_fill_in_defaults_for_missing_keys(self) -> None:
        """A stored payload only has to carry the fields it actually set."""
        assert BackupPayload.model_validate(
            {"retention": {"latest": 5}}
        ).model_dump() == {
            "retention": {
                "latest": 5,
                "daily": 7,
                "weekly": 4,
                "monthly": 6,
                "upgrades": 3,
            },
        }
        assert CatalogPayload().model_dump() == {
            "last_synced_at": None,
            "last_status": "never_synced",
            "last_stats": None,
            "last_import": None,
        }

    def test_payload_models_reject_out_of_range_values(self) -> None:
        """Ranges are declared once on the payload rather than clamped ad hoc."""
        with pytest.raises(ValueError, match="latest"):
            BackupPayload.model_validate({"retention": {"latest": 0}})


@pytest.mark.parametrize(
    ("payload", "enabled", "starts"),
    [
        (CatalogPayload(), True, True),
        (
            CatalogPayload(last_synced_at=datetime(2026, 1, 1, tzinfo=UTC)),
            True,
            False,
        ),
        (CatalogPayload(), False, False),
    ],
)
async def test_a_first_start_syncs_the_catalog_overturedb_starts_enabled_with(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    payload: CatalogPayload,
    enabled: bool,
    starts: bool,
    *,
    app_config: Settings,
    database: Database,
) -> None:
    async def saved(*_args: object, **_kwargs: object) -> Schedule[CatalogPayload]:
        return Schedule(
            enabled=enabled,
            cron_expression="0 3 * * *",
            payload=payload,
            updated_at=None,
        )

    service = CatalogService(
        app_version="1.0.0",
        scheduler=SchedulerService(app_config=app_config),
        publisher=NullEventPublisher(),
        app_config=app_config,
        database=database,
        config_dir=tmp_path,
        needs=AssetNeeds(
            database=database,
            provider_registry=NoopProviderRegistry(),
        ),
    )
    started: list[bool] = []
    monkeypatch.setattr(service_module, "load_schedule", saved)

    def schedule_job(_schedule: object) -> None:
        return None

    monkeypatch.setattr(service, "_schedule_job", schedule_job)
    monkeypatch.setattr(service, "start_background_sync", lambda: started.append(True))

    await service.start()

    assert bool(started) is starts


async def test_a_scheduled_sync_is_skipped_while_one_runs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    *,
    app_config: Settings,
    database: Database,
) -> None:
    caplog.set_level("INFO")
    scheduler = SchedulerService(app_config=app_config)
    service = CatalogService(
        app_version="1.0.0",
        config_dir=tmp_path,
        scheduler=scheduler,
        publisher=NullEventPublisher(),
        app_config=app_config,
        database=database,
        needs=AssetNeeds(database=database, provider_registry=NoopProviderRegistry()),
    )
    release = asyncio.Event()
    started_by: list[str | None] = []

    async def held(context: JobContext) -> None:
        started_by.append(context.schedule)
        await release.wait()

    monkeypatch.setattr(service, "run_sync", held)

    await service.set_enabled(enabled=True)
    await scheduler.trigger_job("catalog_sync")
    assert "already running" not in caplog.text
    await scheduler.trigger_job("catalog_sync")
    assert "already running" in caplog.text
    # Its events name the schedule, which "Scheduled runs only" rules look for.
    assert started_by == ["Automatic sync"]

    release.set()
    await service.job.wait_idle()
