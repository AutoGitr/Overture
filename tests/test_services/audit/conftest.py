"""Fixtures the audit tests share."""

lazy from collections.abc import AsyncIterator
lazy from concurrent.futures import ThreadPoolExecutor
lazy from functools import partial
lazy from pathlib import Path

lazy import pytest

lazy from overture.config import Settings
lazy from overture.db.session import Database
lazy from overture.services.image_workers import ImageWorkers
lazy from tests.helpers.audit_helpers import MakeContext, make_audit_context


@pytest.fixture
async def image_workers(app_config: Settings) -> AsyncIterator[ImageWorkers]:
    service = ImageWorkers(app_config.IMAGE_WORKERS, executor=ThreadPoolExecutor(1))
    yield service
    await service.close()


@pytest.fixture
def make_context(
    tmp_path: Path,
    *,
    app_config: Settings,
    database: Database,
    image_workers: ImageWorkers,
) -> MakeContext:
    return partial(
        make_audit_context,
        app_config=app_config,
        database=database,
        config_dir=tmp_path / "config",
        image_workers=image_workers,
    )
