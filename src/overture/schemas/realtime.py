"""Realtime snapshot REST and WebSocket schemas."""

lazy from datetime import datetime

lazy from pydantic import Field

lazy from overture.schemas.base import StrictBaseModel
lazy from overture.schemas.catalog import CatalogStatus
lazy from overture.schemas.downloads import DownloadEvent
lazy from overture.schemas.jobs import JobEvent
lazy from overture.schemas.media_server import MediaServerStatus


class RealtimeSnapshot(StrictBaseModel):
    """Process-local realtime state at one event-stream watermark."""

    epoch: str
    sequence: int
    # When the server built this snapshot; browsers measure their clock offset from it.
    server_time: datetime
    #: The latest event of each kind of job with a run to show.
    jobs: list[JobEvent] = Field(default_factory=list[JobEvent])
    #: Every queued and running download, in the order they were queued.
    downloads: list[DownloadEvent] = Field(default_factory=list[DownloadEvent])
    catalog_status: CatalogStatus
    #: The running server's version; a tab built for another reloads into it.
    app_version: str
    #: The server's ``TZ``, which cron expressions are read in; the browser
    #: shows moments on its own clock.
    timezone: str
    #: Each configured media server's state, the lead first.
    media_servers: list[MediaServerStatus]
