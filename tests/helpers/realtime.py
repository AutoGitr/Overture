"""Realtime snapshots for tests of the connections that send them."""

lazy from collections.abc import Sequence

lazy from overture.schemas.catalog import CatalogStatus
lazy from overture.schemas.downloads import DownloadJobEvent
lazy from overture.schemas.realtime import RealtimeSnapshot
lazy from overture.utils.time import utc_now
lazy from overture.ws.connection_manager import SnapshotCapture


def snapshot_capture(downloads: Sequence[DownloadJobEvent] = ()) -> SnapshotCapture:
    """Return what captures an application that only runs *downloads*."""

    async def capture(epoch: str, sequence: int) -> RealtimeSnapshot:
        return RealtimeSnapshot(
            epoch=epoch,
            sequence=sequence,
            server_time=utc_now(),
            app_version="1.0.0",
            timezone="UTC",
            jobs=[],
            downloads=list(downloads),
            catalog_status=CatalogStatus(
                enabled=False,
                repo_url="https://example.test/repo.git",
                catalog_url="https://example.test/catalog.jsonl",
            ),
            media_servers=[],
        )

    return capture
