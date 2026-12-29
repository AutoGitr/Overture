"""Build coherent process-local realtime snapshots."""

lazy from dataclasses import dataclass

lazy from overture.jobs.registry import Jobs
lazy from overture.media_servers.registry import Provider, ProviderRegistry
lazy from overture.schemas.media_server import MediaServerStatus
lazy from overture.schemas.realtime import RealtimeSnapshot
lazy from overture.services.catalog.service import CatalogService
lazy from overture.services.downloads.queue import DownloadQueue
lazy from overture.utils.time import utc_now


def media_server_status(provider: Provider) -> MediaServerStatus:
    """Return the public form of one media server's health."""
    health = provider.health.current
    return MediaServerStatus(
        server_id=provider.server_id,
        title=provider.server.title,
        state=health.state,
        message=health.message,
    )


@dataclass(slots=True, frozen=True)
class RealtimeSnapshotBuilder:
    """Builds what a client is sent as it connects: everything events change."""

    jobs: Jobs
    provider_registry: ProviderRegistry
    app_version: str
    #: The app's ``TZ``, which every time is shown in.
    timezone: str
    downloads: DownloadQueue
    catalog: CatalogService

    async def capture(self, epoch: str, sequence: int) -> RealtimeSnapshot:
        """Read the process-local state, and only then what has to be waited for."""
        jobs = [slot.latest for slot in self.jobs if slot.latest is not None]
        media_servers = [
            media_server_status(provider)
            for provider in self.provider_registry.providers()
        ]
        return RealtimeSnapshot(
            epoch=epoch,
            sequence=sequence,
            app_version=self.app_version,
            timezone=self.timezone,
            jobs=jobs,
            media_servers=media_servers,
            downloads=[download.event for download in self.downloads.active],
            catalog_status=await self.catalog.get_status(),
            server_time=utc_now(),
        )
