"""The download workers, and how one download job runs."""

lazy import asyncio
lazy import logging
lazy from collections.abc import (
    Awaitable,
    Callable,
)
lazy from enum import Enum, auto
lazy from functools import partial
lazy from typing import Protocol

lazy from sqlmodel.ext.asyncio.session import AsyncSession

lazy from overture.config import Settings
lazy from overture.db.models.download_job import DownloadJob
lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.session import Database
lazy from overture.db.stored import stored_id
lazy from overture.domain import (
    ACTIVE_JOB_STATUSES,
    ArtType,
    AssetScope,
    DownloadStatus,
    JobStatus,
    JobType,
    ServerAsset,
)
lazy from overture.media_servers.errors import MediaServerError
lazy from overture.media_servers.registry import ProviderRegistry
lazy from overture.repositories.downloads import DownloadJobRepository
lazy from overture.schemas.art import SaveCollectionArtRequest
lazy from overture.services.downloads.art import DownloadArtHandler
lazy from overture.services.downloads.collection_theme import store_collection_theme
lazy from overture.services.downloads.events import DownloadEventPublisher
lazy from overture.services.downloads.queue import (
    DownloadQueue,
    complete_running_job,
)
lazy from overture.services.downloads.results import (
    DownloadedTheme,
    DownloadResult,
    DownloadTarget,
    PreparedDownload,
)
lazy from overture.services.downloads.theme import DownloadThemeHandler
lazy from overture.services.downloads.youtube import (
    DownloadError,
)
lazy from overture.services.items.completion import auto_unmonitor_completed
lazy from overture.services.items.library import emit_library_item_upserted
lazy from overture.services.servers.identity import ServerCopy, resolve_owners
lazy from overture.services.storage import media_files
lazy from overture.services.storage.media_files import (
    StoredFile,
)
lazy from overture.utils.failures import EXPECTED_ERRORS
lazy from overture.utils.hashing import compute_bytes_hash
lazy from overture.utils.locks import KeyedLock
lazy from overture.utils.progress import ProgressCallback, ProgressUpdate
lazy from overture.utils.threads import owned_thread
lazy from overture.utils.time import utc_now
lazy from overture.ws.events import EventPublisher

logger = logging.getLogger(__name__)


class CollectionArtPlacer(Protocol):
    """Uploads art chosen for a collection to its copies on the media servers.

    Collection art owns the upload; the queue only runs the job that asks for it.
    """

    async def apply(
        self, collection_id: int, art_type: ArtType, body: SaveCollectionArtRequest
    ) -> object:
        """Upload *body*'s art to each server copy of the collection and record it."""
        ...


class _Placed(Enum):
    """How a download's content ended up in place."""

    WRITTEN = auto()
    #: The place already held these bytes, so nothing was written.
    UNCHANGED = auto()
    UPLOADED = auto()


def _replaced_assets(job: DownloadJob) -> tuple[ServerAsset, ...]:
    """Return the assets of the refreshed item that a finished download replaces.

    A season poster belongs to the season rather than the refreshed item, so
    it unlocks nothing there.
    """
    if job.job_type is JobType.THEME:
        return (ServerAsset.THEME,)
    if job.art_type is None or job.art_type.owned_by_season:
        return ()
    return (job.art_type.server_asset,)


def _lock_key(job: DownloadJob) -> int | str:
    """Return the asset lock that writing *job*'s asset takes."""
    return AssetScope(job.media_item_id, job.collection_id).lock_key


def _job_title(job: DownloadJob, item: MediaItem | None) -> str | None:
    """Return the name a job's events use for what it writes."""
    if job.job_type.for_collection:
        return job.collection_title
    return item.title if item else None


class DownloadRunner:
    """The workers that claim queued downloads, and how each job runs.

    A job is fetched, then written to the item's folders under its asset
    lock, or uploaded to the media servers, and recorded done.
    """

    def __init__(
        self,
        *,
        queue: DownloadQueue,
        art_handler: DownloadArtHandler,
        theme_handler: DownloadThemeHandler,
        collection_art: CollectionArtPlacer,
        provider_registry: ProviderRegistry,
        events: DownloadEventPublisher,
        publisher: EventPublisher,
        asset_locks: KeyedLock[int | str],
        app_config: Settings,
        database: Database,
    ) -> None:
        self._queue = queue
        self._database = database
        self.art_handler = art_handler
        self.theme_handler = theme_handler
        self._collection_art = collection_art
        self._provider_registry = provider_registry
        self._events = events
        self._publisher = publisher
        self._asset_locks = asset_locks
        self._lane_sizes = {
            JobType.ART: app_config.ART_DOWNLOAD_WORKERS,
            JobType.THEME: app_config.THEME_DOWNLOAD_WORKERS,
        }
        self._worker_tasks: list[asyncio.Task[None]] = []
        self._shutdown_task: asyncio.Task[None] | None = None

    async def start(self) -> None:
        """Cancel interrupted downloads and start the workers of each lane."""
        if self._worker_tasks:
            return
        self._shutdown_task = None
        self._queue.open()
        await self._queue.interrupt_active()
        if self._queue.closed:
            return
        for lane, size in self._lane_sizes.items():
            for _ in range(size):
                task = asyncio.create_task(self._worker(lane))
                task.add_done_callback(self._worker_done)
                self._worker_tasks.append(task)
        logger.debug(
            "Download workers started: %s",
            ", ".join(
                f"{size} {lane} workers" for lane, size in self._lane_sizes.items()
            ),
        )

    async def stop(self) -> None:
        """Close the queue, stop the workers and cancel active downloads."""
        if self._shutdown_task is None:
            self._shutdown_task = asyncio.create_task(self._stop())
        await asyncio.shield(self._shutdown_task)

    async def _stop(self) -> None:
        self._queue.close()
        for task in self._worker_tasks:
            task.cancel()
        if self._worker_tasks:
            await asyncio.gather(*self._worker_tasks, return_exceptions=True)
            self._worker_tasks.clear()
        await self._queue.interrupt_active()
        logger.debug("Download workers stopped")

    @property
    def healthy(self) -> bool:
        """Every configured worker must be alive."""
        alive = sum(not task.done() for task in self._worker_tasks)
        return not self._queue.closed and alive == sum(self._lane_sizes.values())

    @staticmethod
    def _worker_done(task: asyncio.Task[None]) -> None:
        if not task.cancelled() and (failure := task.exception()) is not None:
            logger.error(
                "A download lane stopped: its jobs could not be saved",
                exc_info=failure,
            )

    async def _worker(self, lane: JobType) -> None:
        """Run the jobs of one lane, one at a time, until the queue closes."""
        while (job_id := await self._queue.claim(lane)) is not None:
            await self.process_job(job_id)

    async def process_job(self, job_id: str) -> None:
        """Run one claimed download job, and tell any watching run how it ended."""
        await self._queue.run(job_id, self._process)

    async def _process(self, job_id: str) -> None:
        """Run one job, failing it when it fails past its own handling."""
        try:
            await self._run_job(job_id)
        except Exception as original:
            logger.exception("Download %s failed unexpectedly", job_id)
            try:
                async with self._database.read_session() as session:
                    job = await DownloadJobRepository(session).get(job_id)
                if job is not None and job.status not in {
                    JobStatus.DONE,
                    JobStatus.CANCELLED,
                }:
                    await self.fail_job(job, "Download failed", title=None)
            except Exception:
                logger.exception(
                    "Could not record that download %s failed; stopping its lane",
                    job_id,
                )
                raise RuntimeError(
                    "Download failure persistence unavailable"
                ) from original

    async def _run_job(self, job_id: str) -> None:
        """Mark one job, do the work, and record the result.

        The work between the two transactions is a network fetch, a file
        write and a hash - or a YouTube download and a transcode. None of it
        is database work, so none of it happens with the write lock held.
        """
        started = await self._start_job(job_id)
        if started is None:
            return
        job, item = started
        title = _job_title(job, item)

        async def progress(update: ProgressUpdate) -> None:
            await self._emit_progress(job, update, title=title)

        copies: list[ServerCopy] = []
        try:
            if job.job_type is JobType.COLLECTION_ART:
                # The upload takes the collection's locks itself.
                await self._queue.save(
                    job.id,
                    self._commit(
                        job,
                        job.collection_title,
                        partial(self._upload_collection_art, job),
                    ),
                )
                return
            if job.job_type is JobType.COLLECTION_THEME:
                await self._run_collection_theme_job(job, progress)
                return
            if item is None:
                raise DownloadError("Media item not found")
            if job.job_type is JobType.ART:
                downloaded = await self.art_handler.download(job, item, progress)
            else:
                downloaded = await self.theme_handler.download(job, item, progress)
            # Downloads of one item run side by side; only writing its files
            # takes the item's lock, which sync and refreshes share. The item
            # is read again under it, as a sync may have moved its folder.
            async with self._asset_locks.acquire(_lock_key(job)):
                async with self._database.read_session() as session:
                    current = await session.get(MediaItem, item.id)
                if current is None:
                    raise DownloadError("Media item not found")
                item = current
                copies = await resolve_owners(
                    stored_id(item),
                    None,
                    database=self._database,
                    provider_registry=self._provider_registry,
                    discover=False,
                )
                target = (
                    await self.art_handler.target(
                        job,
                        item,
                        downloaded,
                        {copy.provider.server_type for copy in copies},
                    )
                    if job.job_type is JobType.ART
                    else self.theme_handler.target(item)
                )
                written = await self._queue.save(
                    job.id,
                    self._commit(
                        job,
                        item.title,
                        partial(self._write_files, job, downloaded, target),
                    ),
                )
        except EXPECTED_ERRORS as exc:
            await self.fail_job(job, exc, title=title)
            return

        if job.status is not JobStatus.DONE or not written:
            return
        for copy in copies:
            try:
                await copy.provider.refresh_item(
                    copy.server_item_id, unlock=_replaced_assets(job)
                )
            except MediaServerError as exc:
                logger.warning(
                    "Could not refresh %s on %s: %s",
                    item.title,
                    copy.provider.server.title,
                    exc,
                )

    async def _start_job(
        self, job_id: str
    ) -> tuple[DownloadJob, MediaItem | None] | None:
        """Mark one job running, and return the rows the work needs."""
        async with self._database.write_session() as session:
            job = await DownloadJobRepository(session).get(job_id)
            if not job or job.status not in ACTIVE_JOB_STATUSES:
                return None

            item: MediaItem | None = None
            if not job.job_type.for_collection:
                item = (
                    await session.get(MediaItem, job.media_item_id)
                    if job.media_item_id is not None
                    else None
                )
            if job.job_type.for_collection or item:
                job.status = JobStatus.RUNNING
                session.add(job)

        if not job.job_type.for_collection and not item:
            await self.fail_job(job, "Media item not found", title=None)
            return None

        await self._events.publish(
            job, DownloadStatus.STARTED, title=_job_title(job, item)
        )
        return job, item

    async def _is_running(self, job_id: str) -> bool:
        """Return whether nothing has ended the job since it started.

        Read behind the write lock: :meth:`DownloadQueue.cancel_jobs` decides
        which jobs are saving under it, so a cancel it has not committed yet is waited
        for rather than missed.
        """
        async with self._database.write_session() as session:
            job = await DownloadJobRepository(session).get(job_id)
        return job is not None and job.status is JobStatus.RUNNING

    async def _commit(
        self,
        job: DownloadJob,
        title: str | None,
        place: Callable[[], Awaitable[_Placed]],
    ) -> bool:
        """Put a running job's content in place, record it and announce it.

        The one way every download ends well: *place* writes or uploads the
        content and records the job done through the ledger; a job something
        else ended first is left as it is, and a failure fails the job.

        Returns:
            Whether anything in place changed; ``False`` also when the job
            failed or had already ended.
        """
        try:
            if not await self._is_running(job.id):
                return False
            placed = await place()
        except EXPECTED_ERRORS as exc:
            await self.fail_job(job, exc, title=title)
            return False
        if job.status is not JobStatus.DONE:
            return False
        unchanged = placed is _Placed.UNCHANGED
        self._queue.settle(
            job.id, unchanged=unchanged, uploaded=placed is _Placed.UPLOADED
        )
        await self._events.publish(
            job, DownloadStatus.COMPLETED, title=title, unchanged=unchanged
        )
        if job.media_item_id is not None:
            await emit_library_item_upserted(
                job.media_item_id,
                "download",
                self._publisher,
                database=self._database,
            )
        return not unchanged

    async def _write_files(
        self, job: DownloadJob, downloaded: PreparedDownload, target: DownloadTarget
    ) -> _Placed:
        """Write the download into each of a title's paths that lacks these bytes."""
        data_hash = downloaded.file_hash or compute_bytes_hash(downloaded.data)
        for path in target.paths:
            await owned_thread(media_files.validate_target, path, target.trusted_root)
        written = False
        recorded: StoredFile | None = None
        for path in target.paths:
            stored = await owned_thread(media_files.identical_file, path, data_hash)
            if stored is None:
                written = True
                stored = await media_files.write_file_async(
                    path, downloaded.data, target.trusted_root, file_hash=data_hash
                )
            else:
                logger.debug(
                    "Download %s is identical to %s; nothing written", job.id, path
                )
            recorded = recorded or stored
        if recorded is None:
            raise DownloadError("The download has nowhere to go")
        await self.record_job(job, downloaded.result, recorded)
        return _Placed.WRITTEN if written else _Placed.UNCHANGED

    async def _run_collection_theme_job(
        self, job: DownloadJob, progress: ProgressCallback
    ) -> None:
        """Download and deliver one collection theme under the collection lock."""
        audio_bytes, downloaded = await self.theme_handler.download_youtube(
            job.target_url, progress
        )
        # The upload is the write: one collection takes one at a time.
        async with self._asset_locks.acquire(_lock_key(job)):
            await self._queue.save(
                job.id,
                self._commit(
                    job,
                    job.collection_title,
                    partial(
                        self._upload_collection_theme, job, audio_bytes, downloaded
                    ),
                ),
            )

    async def _upload_collection_theme(
        self, job: DownloadJob, audio_bytes: bytes, downloaded: DownloadedTheme
    ) -> _Placed:
        """Store the theme on each server copy and record it."""
        await store_collection_theme(
            job,
            audio_bytes,
            downloaded,
            provider_registry=self._provider_registry,
            publisher=self._publisher,
            database=self._database,
        )
        return _Placed.UPLOADED

    async def _upload_collection_art(self, job: DownloadJob) -> _Placed:
        """Upload the chosen art to each server copy and record it."""
        if job.collection_id is None or job.art_type is None:
            raise DownloadError("The download names no collection slot")
        await self._collection_art.apply(
            job.collection_id,
            job.art_type,
            SaveCollectionArtRequest(
                url=job.target_url,
                upload_hash=job.upload_hash,
                poster_style=job.poster_style,
            ),
        )
        await complete_running_job(self._database, job)
        return _Placed.UPLOADED

    async def record_job(
        self, job: DownloadJob, downloaded: DownloadResult, stored: StoredFile
    ) -> None:
        """Store what the download produced and mark the job done."""

        async def _record(session: AsyncSession, _now: object) -> bool:
            item = await session.get(MediaItem, job.media_item_id)
            if not item:
                return False
            await downloaded.record(session, item, stored)
            await auto_unmonitor_completed(session, item)
            return True

        await complete_running_job(self._database, job, _record)

    async def _emit_progress(
        self,
        job: DownloadJob,
        update: ProgressUpdate,
        *,
        title: str | None,
    ) -> None:
        """Record how far one job has come, and say so."""
        job.progress_percent = update.percent
        await self._events.publish(
            job,
            DownloadStatus.PROGRESS,
            title=title,
            **update._asdict(),
        )

    async def fail_job(
        self, job: DownloadJob, error: object, *, title: str | None
    ) -> None:
        """Mark one job failed, unless it already ended otherwise."""
        safe_msg = str(error)
        completed_at = utc_now()

        async with self._database.write_session() as session:
            stored = await DownloadJobRepository(session).get(job.id)
            if stored:
                if stored.status in {JobStatus.CANCELLED, JobStatus.DONE}:
                    return
                stored.status = JobStatus.FAILED
                stored.error_message = safe_msg
                stored.completed_at = completed_at
                session.add(stored)

        job.status = JobStatus.FAILED
        job.error_message = safe_msg
        job.completed_at = completed_at
        # The interface names only the title, so the job's ID is here.
        logger.warning(
            "Download %s (%s of %s) failed: %s",
            job.id,
            job.art_type or job.job_type,
            title or "an untitled target",
            safe_msg,
        )
        self._queue.settle(job.id, safe_msg)
        await self._events.publish(
            job, DownloadStatus.FAILED, title=title, error=safe_msg
        )
