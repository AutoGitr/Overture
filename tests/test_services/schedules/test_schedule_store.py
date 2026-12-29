"""Database-backed schedule helper coverage."""

lazy from datetime import UTC, datetime

lazy import pytest
lazy from pydantic import ValidationError
lazy from sqlmodel import select
lazy from sqlmodel.ext.asyncio.session import AsyncSession

lazy from overture.db.models.saved_schedule import SavedSchedule
lazy from overture.domain import ScheduleKind
lazy from overture.repositories.saved_schedules import SavedScheduleRepository
lazy from overture.schemas.backup import BackupRetention
lazy from overture.schemas.catalog import CatalogSyncStats
lazy from overture.services.schedules.store import (
    BACKUP_SCHEDULE,
    CATALOG_SCHEDULE,
    CatalogPayload,
    load_schedule,
    patch_payload,
    save_schedule,
)

SYNCED = datetime(2026, 1, 1, tzinfo=UTC)
PATCHED = datetime(2026, 2, 2, tzinfo=UTC)


async def test_loading_an_unsaved_schedule_returns_defaults_and_writes_no_row(
    db_session: AsyncSession,
) -> None:
    """Reading a schedule must never have a side effect on the database.

    A status endpoint or a scheduled run calls ``load_schedule`` far more
    often than anyone ever calls ``save_schedule``, so if reading wrote a row
    the first time, nearly every read anywhere in the app would silently open
    a write transaction. The declared defaults exist precisely so a read can
    answer without needing a row to exist yet; only ``save_schedule`` is
    allowed to create one.
    """
    backup = await load_schedule(db_session, BACKUP_SCHEDULE)
    public = await load_schedule(db_session, CATALOG_SCHEDULE)

    assert backup.payload.retention == BackupRetention()
    assert backup.enabled is True
    assert public.payload.last_status == "never_synced"
    assert public.enabled is True

    rows = (await db_session.exec(select(SavedSchedule))).all()
    assert rows == []


async def test_saving_a_schedule_round_trips_its_typed_payload(
    db_session: AsyncSession,
) -> None:
    saved = await save_schedule(
        db_session,
        CATALOG_SCHEDULE,
        enabled=True,
        payload=CatalogPayload(
            last_synced_at=SYNCED,
            last_status="success",
            last_stats=CatalogSyncStats(items=3),
        ),
    )

    assert saved.enabled is True
    assert saved.payload.last_synced_at == SYNCED
    assert saved.payload.last_status == "success"
    assert saved.payload.last_stats == CatalogSyncStats(items=3)


async def test_patching_a_payload_leaves_the_other_fields_alone(
    db_session: AsyncSession,
) -> None:
    await save_schedule(
        db_session,
        CATALOG_SCHEDULE,
        payload=CatalogPayload(
            last_status="success", last_stats=CatalogSyncStats(items=3)
        ),
    )

    patched = await patch_payload(
        db_session,
        CATALOG_SCHEDULE,
        last_synced_at=PATCHED,
    )

    assert patched.payload.last_synced_at == PATCHED
    assert patched.payload.last_status == "success"
    assert patched.payload.last_stats == CatalogSyncStats(items=3)


async def test_patching_rejects_unknown_fields_and_invalid_values(
    db_session: AsyncSession,
) -> None:
    with pytest.raises(ValueError, match="Unknown schedule payload fields"):
        await patch_payload(db_session, CATALOG_SCHEDULE, app_config=None)
    with pytest.raises(ValidationError):
        await patch_payload(db_session, CATALOG_SCHEDULE, last_status="ok")


async def test_repository_singleton_reads_saved_kind_without_creating(
    db_session: AsyncSession,
) -> None:
    repo = SavedScheduleRepository(db_session)
    assert await repo.singleton(ScheduleKind.BACKUP) is None

    await save_schedule(
        db_session,
        BACKUP_SCHEDULE,
        enabled=False,
        cron_expression="0 4 * * *",
    )

    row = await repo.singleton(ScheduleKind.BACKUP)
    assert row is not None
    assert row.kind is ScheduleKind.BACKUP
    assert await repo.singleton(ScheduleKind.CATALOG) is None


async def test_repository_rename_and_move_skip_singleton_schedules(
    db_session: AsyncSession,
) -> None:
    assets = SavedSchedule(
        kind=ScheduleKind.ASSETS,
        name="Nightly",
        enabled=True,
        cron_expression="0 1 * * *",
        payload={"collection_groups": ["Sci-Fi"], "library_ids": ["lib-1"]},
        created_at=SYNCED,
        updated_at=SYNCED,
    )
    sync = SavedSchedule(
        kind=ScheduleKind.SYNC,
        name="Daily",
        enabled=True,
        cron_expression="0 2 * * *",
        payload={"collection_groups": ["Sci-Fi"], "library_ids": ["lib-1"]},
        created_at=SYNCED,
        updated_at=SYNCED,
    )
    backup = SavedSchedule(
        kind=ScheduleKind.BACKUP,
        name="backup",
        enabled=True,
        cron_expression="0 3 * * *",
        payload={"collection_groups": ["Sci-Fi"], "library_ids": ["lib-1"]},
        created_at=SYNCED,
        updated_at=SYNCED,
    )
    catalog = SavedSchedule(
        kind=ScheduleKind.CATALOG,
        name="catalog",
        enabled=True,
        cron_expression="0 0 * * *",
        payload={"collection_groups": ["Sci-Fi"], "library_ids": ["lib-1"]},
        created_at=SYNCED,
        updated_at=SYNCED,
    )
    repo = SavedScheduleRepository(db_session)
    db_session.add_all((assets, sync, backup, catalog))
    await db_session.flush()

    await repo.rename_group("Sci-Fi", "Science Fiction")
    await repo.move_library("lib-1", "lib-2")

    assert assets.payload["collection_groups"] == ["Science Fiction"]
    assert assets.payload["library_ids"] == ["lib-2"]
    assert sync.payload["collection_groups"] == ["Science Fiction"]
    assert sync.payload["library_ids"] == ["lib-2"]
    assert backup.payload == {
        "collection_groups": ["Sci-Fi"],
        "library_ids": ["lib-1"],
    }
    assert catalog.payload == {
        "collection_groups": ["Sci-Fi"],
        "library_ids": ["lib-1"],
    }


async def test_a_schedule_of_other_groups_keeps_them(db_session: AsyncSession) -> None:
    other = SavedSchedule(
        kind=ScheduleKind.SYNC,
        name="Daily",
        enabled=True,
        cron_expression="0 2 * * *",
        payload={"collection_groups": ["Holidays"]},
        created_at=SYNCED,
        updated_at=SYNCED,
    )
    repo = SavedScheduleRepository(db_session)
    db_session.add(other)
    await db_session.flush()

    await repo.rename_group("Sci-Fi", "Science Fiction")

    assert other.payload == {"collection_groups": ["Holidays"]}
