"""A sync's scratch listing."""

lazy import asyncio
lazy import gc
lazy from pathlib import Path

lazy import pytest

lazy from overture.services.sync.staging import StagedListing


async def test_a_sync_stopped_while_its_listing_opens_closes_it(tmp_path: Path) -> None:
    async def sync() -> None:
        async with StagedListing.at(tmp_path / "listing.db"):
            pytest.fail("It was stopped before")

    task = asyncio.create_task(sync())
    await asyncio.sleep(0)
    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task
    # An unclosed connection warns as it is collected, which fails the test.
    gc.collect()
