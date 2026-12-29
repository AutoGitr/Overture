"""The download queue: what is waiting, what is running and how each ended."""

lazy import asyncio
lazy import itertools
lazy import logging
lazy import uuid
lazy from collections.abc import Callable, Iterable
lazy from dataclasses import dataclass, field
lazy from typing import NamedTuple

lazy from sqlalchemy import event
lazy from sqlalchemy.orm import Session
lazy from sqlmodel.ext.asyncio.session import AsyncSession

lazy from overture.catalog_contract.contract import ART_SOURCE_LABELS
lazy from overture.domain import (
    ArtSource,
    CollectionPosterStyle,
    DownloadStatus,
    JobOutcome,
    ServerAsset,
)
lazy from overture.jobs.lifecycle import INTERRUPTED_MESSAGE
lazy from overture.jobs.progress_log import asset_target, log_entry
lazy from overture.schemas.common import SaveSelectionResponse
lazy from overture.schemas.downloads import (
    DownloadEvent,
    DownloadTarget,
)
lazy from overture.services.collection_policy.locks import collection_lock
lazy from overture.utils.art_urls import art_source_label
lazy from overture.utils.errors import ConflictError
lazy from overture.utils.waiting import someone_waits
lazy from overture.ws.events import EventPublisher

logger = logging.getLogger(__name__)


class TargetGoneError(Exception):
    """What a download is for was deleted before its content was stored."""


@dataclass(slots=True, frozen=True)
class JobTarget:
    """The one asset a download fills, and where its content comes from."""

    asset: ServerAsset
    #: The art's link, a theme's YouTube ID, or the hash of an uploaded image.
    source: str
    #: The title whose asset it is, or the season's title.
    media_item_id: int | None = None
    season_id: int | None = None
    collection_id: int | None = None
    #: *source* is an image the image cache keeps rather than a link.
    uploaded: bool = False
    #: Which OvertureDB poster a collection poster link is contributed as.
    poster_style: CollectionPosterStyle | None = None

    @property
    def slot(self) -> tuple[ServerAsset, int | None, int | None, int | None]:
        """The asset it fills, whatever its source: one download at a time does."""
        return self.asset, self.media_item_id, self.season_id, self.collection_id

    @property
    def lock_key(self) -> int | str:
        """The asset lock that writing the asset takes."""
        if self.media_item_id is not None:
            return self.media_item_id
        return collection_lock(self.collection_id)

    @property
    def source_label(self) -> str:
        """Where the content comes from, as events name it."""
        if self.asset is ServerAsset.THEME:
            return "YouTube"
        if self.uploaded:
            return ArtSource.UPLOAD.label
        source = art_source_label(self.source)
        return ART_SOURCE_LABELS.get(source, source)


class Ending(NamedTuple):
    """How a download ended, as every log says it."""

    outcome: JobOutcome
    reason: str


@dataclass(slots=True, eq=False)
class Download:
    """One queued or running download."""

    target: JobTarget
    #: What the title or collection is called.
    title: str
    #: Someone is waiting on it, such as art chosen by hand: it goes first.
    waited_on: bool
    id: str = field(default_factory=lambda: str(uuid.uuid4()))
    #: The last event published for it, which a new connection is sent.
    event: DownloadEvent = field(init=False)
    #: Set once, when it ends.
    ended: asyncio.Future[Ending] = field(
        init=False, default_factory=lambda: asyncio.get_running_loop().create_future()
    )
    #: What is doing the work, while it runs.
    task: asyncio.Task[None] | None = field(init=False, default=None)

    def __post_init__(self) -> None:
        self.event = self.at(DownloadStatus.PENDING)

    def at(
        self, status: DownloadStatus, *, error: str | None = None, **fields: object
    ) -> DownloadEvent:
        """Return the event that reports the download at *status*."""
        target = self.target
        return DownloadEvent.model_validate(
            {
                "id": self.id,
                "status": status,
                "target": DownloadTarget(
                    asset=target.asset,
                    media_item_id=target.media_item_id,
                    season_id=target.season_id,
                    collection_id=target.collection_id,
                    title=self.title,
                    source=target.source_label,
                ),
                "error": error,
                **fields,
            }
        )

    @property
    def label(self) -> str:
        """The asset, as job logs name their targets."""
        target = self.target
        return asset_target(
            self.title, target.asset, collection=target.collection_id is not None
        )


class QueuedJob(NamedTuple):
    """The download an asset is filled by."""

    download: Download
    #: It is new, rather than an active one reused.
    created: bool


def selection_response(queued: QueuedJob | None) -> SaveSelectionResponse:
    """Describe a recorded selection by the download that fetches it, if one does."""
    if queued is None:
        return SaveSelectionResponse(job_id=None, status="selected")
    return SaveSelectionResponse(
        job_id=queued.download.id, status="enqueued" if queued.created else "existing"
    )


class DownloadQueue:
    """The downloads features queue and cancel, handed to a lane's workers in turn.

    Nothing here outlives the application: what a stop interrupts is found
    missing by the next Assets run. A feature changes the queue as part of its
    transaction, holding the asset's lock, and the change takes effect as the
    transaction commits.
    """

    def __init__(self, *, publisher: EventPublisher) -> None:
        self._publisher = publisher
        self._closed = False
        #: The download filling each slot.
        self._active: dict[object, Download] = {}
        self._order = itertools.count()
        #: The waiting downloads: artwork, and apart from it themes. Artwork is
        #: a short fetch and a file write, and a theme a download and a
        #: transcode that can run for a minute, so posters never stand in line
        #: behind themes.
        self._waiting = {
            themes: asyncio.PriorityQueue[tuple[bool, int, Download]]()
            for themes in (False, True)
        }

    @property
    def active(self) -> list[Download]:
        """The downloads waiting and running, in the order they were queued."""
        return list(self._active.values())

    def queue_job(
        self,
        session: AsyncSession,
        target: JobTarget,
        title: str,
        *,
        supersede: bool = True,
    ) -> QueuedJob:
        """Queue a download for *target* once the caller's transaction commits.

        An active download from the same source is reused; one from another
        source is cancelled, unless *supersede* is off and it is reused too.

        Raises:
            ConflictError: When the queue is closed.
        """
        if self._closed:
            raise ConflictError("Downloads are stopping")
        active = self._active.get(target.slot)
        if active is not None and (active.target == target or not supersede):
            return QueuedJob(active, created=False)
        download = Download(target, title, waited_on=someone_waits())
        _after_commit(session, lambda: self._add(download))
        return QueuedJob(download, created=True)

    def _add(self, download: Download) -> None:
        replaced = self._active.get(download.target.slot)
        if replaced is not None:
            self._cancel([replaced])
        if self._closed:
            self.end(download, DownloadStatus.CANCELLED)
            return
        self._active[download.target.slot] = download
        self._waiting[download.target.asset is ServerAsset.THEME].put_nowait(
            (not download.waited_on, next(self._order), download)
        )

    def cancel(
        self, session: AsyncSession, covers: Callable[[JobTarget], bool]
    ) -> None:
        """Cancel the downloads *covers* names once the caller's transaction commits."""
        _after_commit(
            session,
            lambda: self._cancel(
                [download for download in self.active if covers(download.target)]
            ),
        )

    def _release(self, download: Download) -> None:
        """Free the slot, unless a newer download has taken it."""
        if self._active.get(download.target.slot) is download:
            del self._active[download.target.slot]

    def _cancel(self, downloads: Iterable[Download]) -> None:
        for download in downloads:
            self._release(download)
            if download.task is None:
                self.end(download, DownloadStatus.CANCELLED)
            else:
                download.task.cancel()

    async def stop(self, downloads: Iterable[Download]) -> None:
        """Cancel *downloads* and wait until each has ended.

        One already saving its file or upload finishes instead.
        """
        active = [download for download in downloads if not download.ended.done()]
        self._cancel(active)
        if active:
            await asyncio.wait([download.ended for download in active])

    async def close(self) -> None:
        """Refuse new downloads, and stop every active one."""
        self._closed = True
        await self.stop(self.active)

    async def next(self, *, themes: bool) -> Download:
        """Wait for the next download of a theme, or of artwork."""
        while True:
            _, _, download = await self._waiting[themes].get()
            if not download.ended.done():
                return download

    def report(
        self,
        download: Download,
        status: DownloadStatus,
        *,
        error: str | None = None,
        **fields: object,
    ) -> None:
        """Publish how far one download has come."""
        download.event = download.at(status, error=error, **fields)
        self._publisher.publish("download", download.event)

    def end(
        self,
        download: Download,
        status: DownloadStatus,
        *,
        error: str | None = None,
        unchanged: bool = False,
    ) -> None:
        """End one download, unless it already ended, and say how it did.

        The download owns the write, so a written file is logged as info here
        while the Assets run that queued it mirrors it at debug.
        """
        if download.ended.done():
            return
        self._release(download)
        level = logging.INFO
        if status is DownloadStatus.FAILED:
            level = logging.WARNING
            ending = Ending(JobOutcome.ERROR, f"download failed: {error}")
        elif status is DownloadStatus.CANCELLED:
            error = INTERRUPTED_MESSAGE if self._closed else None
            ending = Ending(JobOutcome.SKIPPED, "download cancelled")
        elif unchanged:
            level = logging.DEBUG
            ending = Ending(
                JobOutcome.DOWNLOADED,
                "download is identical to the local file; kept on disk",
            )
        elif download.target.collection_id is not None:
            ending = Ending(JobOutcome.DOWNLOADED, "uploaded to the media server")
        else:
            ending = Ending(JobOutcome.DOWNLOADED, "written to disk")
        entry = log_entry(ending.outcome, download.label, ending.reason)
        logger.log(level, "Download: %s", entry.format())
        self.report(download, status, error=error, unchanged=unchanged)
        download.ended.set_result(ending)


def _after_commit(session: AsyncSession, act: Callable[[], None]) -> None:
    """Run *act* when *session* commits; a transaction that fails leaves it undone."""

    def committed(_session: Session) -> None:
        act()

    event.listen(session.sync_session, "after_commit", committed, once=True)
