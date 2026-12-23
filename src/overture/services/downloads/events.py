"""Download lifecycle event publishing."""

lazy import logging
lazy from functools import partial

lazy from overture.catalog_contract.contract import ART_SOURCE_LABELS
lazy from overture.db.models.download_job import DownloadJob
lazy from overture.domain import (
    ArtSource,
    DownloadStatus,
    JobKind,
    JobOutcome,
    JobStatus,
)
lazy from overture.jobs.lifecycle import publish_job_event
lazy from overture.jobs.progress_log import asset_target, log_entry
lazy from overture.repositories.downloads import TitledJob
lazy from overture.schemas.downloads import DownloadJobEvent
lazy from overture.services.downloads.watch import UPLOADED, WRITTEN
lazy from overture.utils.art_urls import art_source_label
lazy from overture.ws.events import EventPublisher

logger = logging.getLogger(__name__)

_STATUSES = frozendict(
    {
        JobStatus.PENDING: DownloadStatus.PENDING,
        JobStatus.RUNNING: DownloadStatus.PROGRESS,
        JobStatus.DONE: DownloadStatus.COMPLETED,
        JobStatus.FAILED: DownloadStatus.FAILED,
        JobStatus.CANCELLED: DownloadStatus.CANCELLED,
    }
)


def _source(job: DownloadJob) -> str | None:
    """Name where a download comes from: the art's host, or YouTube for themes."""
    if not job.job_type.is_art:
        return "YouTube"
    if job.upload_hash:
        return ArtSource.UPLOAD.label
    if not job.target_url:
        return None
    source = art_source_label(job.target_url)
    return ART_SOURCE_LABELS.get(source, source)


def job_target(job: DownloadJob, title: str | None) -> dict[str, int | str | None]:
    """Return a stable target descriptor for item or collection download events."""
    if job.job_type.for_collection:
        return {
            "target_type": "collection",
            "collection_id": job.collection_id,
            "title": title or job.collection_title,
            "job_type": job.job_type,
            "art_type": job.art_type,
            "source": _source(job),
        }
    return {
        "target_type": "item",
        "source": _source(job),
        "media_item_id": job.media_item_id,
        "title": title,
        "season_id": job.season_id,
        "art_type": job.art_type,
        "job_type": job.job_type,
    }


def _event(
    job: DownloadJob,
    status: DownloadStatus,
    title: str | None,
    *,
    error: str | None = None,
    **fields: object,
) -> DownloadJobEvent:
    """Return the event that reports *job* at *status*."""
    return DownloadJobEvent.model_validate(
        {
            "job": {
                "kind": JobKind.DOWNLOAD,
                "status": status,
                "id": job.id,
                "target": job_target(job, title),
                "error": {"message": error} if error else None,
            },
            **fields,
        }
    )


def _download_label(job: DownloadJob, title: str | None) -> str:
    """Name a download the way job logs name their targets."""
    asset = job.art_type or "theme"
    if job.job_type.for_collection:
        return asset_target(
            title or job.collection_title or f"collection {job.collection_id}",
            asset,
            collection=True,
        )
    return asset_target(title or f"item {job.media_item_id}", asset)


def _log_outcome(job: DownloadJob, title: str | None, event: DownloadJobEvent) -> None:
    """Write a finished download's outcome to the container log as one line.

    The download service owns every file write, so a written file is info here
    while the Assets run that queued it mirrors the write at debug.
    """
    status = event.job.status
    if status is DownloadStatus.COMPLETED and event.unchanged:
        level, outcome = logging.DEBUG, JobOutcome.DOWNLOADED
        reason = "download is identical to the local file; kept on disk"
    elif status is DownloadStatus.COMPLETED:
        level, outcome = logging.INFO, JobOutcome.DOWNLOADED
        reason = UPLOADED if job.job_type.for_collection else WRITTEN
    elif status is DownloadStatus.FAILED:
        level, outcome = logging.WARNING, JobOutcome.ERROR
        error = event.job.error
        reason = f"download failed: {error.message if error else 'unknown error'}"
    elif status is DownloadStatus.CANCELLED:
        level, outcome, reason = logging.INFO, JobOutcome.SKIPPED, "download cancelled"
    else:
        return
    entry = log_entry(outcome, _download_label(job, title), reason)
    logger.log(level, "Download: %s", entry.format())


class DownloadEventPublisher:
    """Publish download lifecycle events and retain reconnect snapshots."""

    def __init__(self, publisher: EventPublisher) -> None:
        self._publisher = publisher
        self._active_events: dict[str, DownloadJobEvent] = {}

    def snapshot_from_jobs(
        self,
        jobs: list[TitledJob],
    ) -> list[DownloadJobEvent]:
        """Return named persisted job views merged with live progress events."""
        snapshots = {
            job.id: _event(
                job,
                _STATUSES[job.status],
                title,
                error=job.error_message,
                percent=job.progress_percent,
                stage=job.status,
            )
            for job, title in jobs
        }
        snapshots.update(
            {
                key: value
                for key, value in self._active_events.items()
                if key in snapshots
            }
        )
        return list(snapshots.values())

    async def publish(
        self,
        job: DownloadJob,
        status: DownloadStatus,
        *,
        title: str | None,
        error: str | None = None,
        **fields: object,
    ) -> None:
        """Publish a typed download lifecycle event.

        The title has no default: every event names the item it is about, and
        a caller that cannot name one says so. A finished download is also
        written to the container log as one outcome line.
        """
        event = _event(job, status, title, error=error, **fields)
        _log_outcome(job, title, event)
        await publish_job_event(
            self._publisher,
            f"{JobKind.DOWNLOAD.event_prefix}.{status}",
            event,
            partial(self.remember_job_event, event),
        )

    def remember_job_event(self, job_event: DownloadJobEvent) -> None:
        """Record one job event in the reconnect projection.

        Called for every published event before it is broadcast, so a browser
        that reconnects mid-download still sees the job it missed.
        """
        if job_event.job.status.running:
            self._active_events[job_event.job.id] = job_event
        else:
            self._active_events.pop(job_event.job.id, None)
