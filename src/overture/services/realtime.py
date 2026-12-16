"""Build coherent process-local realtime snapshots."""

lazy from collections.abc import Collection
lazy from dataclasses import dataclass
lazy from typing import cast

lazy from overture.jobs.slot import ManagedBackgroundJob
lazy from overture.media_servers.health import MediaServerHealth
lazy from overture.media_servers.registry import ProviderRegistry
lazy from overture.schemas.catalog import CatalogStatus
lazy from overture.schemas.downloads import DownloadJobEvent
lazy from overture.schemas.media_server import MediaServerStatus
lazy from overture.schemas.realtime import RealtimeJobSnapshot, RealtimeSnapshot
lazy from overture.services.catalog.service import CatalogService
lazy from overture.services.downloads.queue import DownloadQueue
lazy from overture.utils.time import utc_now
lazy from overture.utils.types import JsonValue


def _job_snapshot(job: ManagedBackgroundJob) -> RealtimeJobSnapshot | None:
    """Return the current running view or latest terminal view for one job slot."""
    snapshot = job.resume_snapshot or job.final_snapshot
    if snapshot is None:
        return None
    return RealtimeJobSnapshot(
        event=snapshot.event,
        data=snapshot.payload.model_dump(mode="json"),
    )


def media_server_status(
    server_id: int, title: str, health: MediaServerHealth
) -> MediaServerStatus:
    """Return the public form of one media server's health."""
    return MediaServerStatus(
        server_id=server_id, title=title, state=health.state, message=health.message
    )


@dataclass(slots=True, frozen=True)
class _Captured:
    """The process-local part of a snapshot, read at its watermark."""

    app_version: str
    timezone: str
    jobs: list[RealtimeJobSnapshot]
    media_servers: list[MediaServerStatus]


@dataclass(slots=True, frozen=True)
class _Gathered:
    """The part of a snapshot that is read from the database."""

    downloads: list[DownloadJobEvent]
    catalog_status: CatalogStatus


@dataclass(slots=True, frozen=True)
class RealtimeSnapshotBuilder:
    """Capture one realtime snapshot without holding the event lock over I/O.

    Reading the download queue and the catalog status are round trips; the
    job slots are process-local dictionaries. Capturing the latter with
    the watermark keeps later events replayable, while gathering the former
    outside the lock keeps jobs free to publish progress.
    """

    jobs: Collection[ManagedBackgroundJob]
    provider_registry: ProviderRegistry
    app_version: str
    #: The app's ``TZ``, which every time is shown in.
    timezone: str
    downloads: DownloadQueue
    catalog: CatalogService

    def capture(self) -> _Captured:
        """Read process-local projections at the snapshot watermark."""
        return _Captured(
            app_version=self.app_version,
            timezone=self.timezone,
            jobs=[
                snapshot
                for job in self.jobs
                if (snapshot := _job_snapshot(job)) is not None
            ],
            media_servers=[
                media_server_status(
                    provider.server_id, provider.server.title, provider.health.current
                )
                for provider in self.provider_registry.providers()
            ],
        )

    async def gather(self) -> _Gathered:
        """Read the parts of the snapshot that need I/O."""
        return _Gathered(
            downloads=await self.downloads.snapshot_events(),
            catalog_status=await self.catalog.get_status(),
        )

    @staticmethod
    def finish(
        captured: _Captured, gathered: _Gathered, epoch: str, sequence: int
    ) -> dict[str, JsonValue]:
        """Return one validated snapshot at the connection manager watermark."""
        snapshot = RealtimeSnapshot(
            epoch=epoch,
            sequence=sequence,
            server_time=utc_now(),
            app_version=captured.app_version,
            timezone=captured.timezone,
            jobs=captured.jobs,
            media_servers=captured.media_servers,
            downloads=gathered.downloads,
            catalog_status=gathered.catalog_status,
        )
        return cast(
            "dict[str, JsonValue]",
            snapshot.model_dump(mode="json"),
        )
