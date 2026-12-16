"""The download queue: job targets, queuing, cancelling and the jobs in flight."""

lazy import asyncio
lazy from collections.abc import (
    Awaitable,
    Callable,
    Collection,
    Coroutine,
    Generator,
    Iterable,
    Sequence,
)
lazy from contextlib import contextmanager
lazy from dataclasses import asdict, dataclass, field
lazy from datetime import datetime
lazy from itertools import batched
lazy from typing import Any, NamedTuple, Self

lazy from sqlmodel.ext.asyncio.session import AsyncSession

lazy from overture.db.models.download_job import DownloadJob
lazy from overture.db.session import CHUNK_SIZE, Database
lazy from overture.domain import (
    ArtType,
    AssetScope,
    CollectionPosterStyle,
    DownloadStatus,
    JobStatus,
    JobType,
)
lazy from overture.jobs.lifecycle import INTERRUPTED_MESSAGE
lazy from overture.repositories.downloads import DownloadJobRepository, TitledJob
lazy from overture.repositories.seasons import SeasonRepository
lazy from overture.schemas.downloads import DownloadJobEvent
lazy from overture.services.downloads.events import DownloadEventPublisher
lazy from overture.services.downloads.watch import DownloadWatch
lazy from overture.utils.errors import ConflictError
lazy from overture.utils.time import utc_now
lazy from overture.utils.waiting import someone_waits, waited_on

#: The job types each worker lane drains. Artwork is a short fetch and a file
#: write; a theme is a YouTube download and a transcode that can run for a
#: minute. They are queued apart, and sized apart, so a library's worth of
#: posters cannot end up stuck behind one theme in a single line.
LANES: frozendict[JobType, tuple[JobType, ...]] = frozendict(
    {
        JobType.ART: (JobType.ART, JobType.COLLECTION_ART),
        JobType.THEME: (JobType.THEME, JobType.COLLECTION_THEME),
    }
)
#: The lane each job type is drained by.
_LANE_OF = frozendict(
    {job_type: lane for lane, types in LANES.items() for job_type in types}
)


@dataclass(slots=True, frozen=True)
class JobTarget:
    """The one asset a download job writes, and where its content comes from.

    Build targets with :meth:`art`, :meth:`theme`, :meth:`collection_art` or
    :meth:`collection_theme`, so a target always names exactly what its job
    type needs.
    """

    job_type: JobType
    #: The link to download, or the YouTube ID of a theme.
    target_url: str | None
    media_item_id: int | None = None
    art_type: ArtType | None = None
    season_id: int | None = None
    collection_id: int | None = None
    collection_title: str | None = None
    #: An uploaded image in the image cache, the source of an art job without a link.
    upload_hash: str | None = None
    #: Which OvertureDB poster a collection poster link is contributed as.
    poster_style: CollectionPosterStyle | None = None

    @classmethod
    def art(
        cls,
        media_item_id: int,
        art_type: ArtType,
        url: str | None,
        *,
        upload_hash: str | None = None,
        season_id: int | None = None,
    ) -> Self:
        """Target one artwork slot of an item, or of one of its seasons.

        The artwork comes from *url*, or from the uploaded image *upload_hash*.

        Raises:
            ValueError: When a season slot names no season, or an item slot
                one, or the target names not exactly one source.
        """
        if art_type.owned_by_season != (season_id is not None):
            raise ValueError("Season artwork requires a season belonging to the item")
        if (url is None) == (upload_hash is None):
            raise ValueError("Artwork comes from a link or an upload")
        return cls(
            JobType.ART,
            url,
            media_item_id=media_item_id,
            art_type=art_type,
            season_id=season_id,
            upload_hash=upload_hash,
        )

    @classmethod
    def theme(cls, media_item_id: int, youtube_id: str) -> Self:
        """Target an item's theme."""
        return cls(JobType.THEME, youtube_id, media_item_id=media_item_id)

    @classmethod
    def collection_art(
        cls,
        collection_id: int,
        title: str,
        art_type: ArtType,
        url: str | None,
        *,
        upload_hash: str | None = None,
        poster_style: CollectionPosterStyle | None = None,
    ) -> Self:
        """Target a collection's poster or background on each server's copy.

        Raises:
            ValueError: When the target names not exactly one source.
        """
        if (url is None) == (upload_hash is None):
            raise ValueError("Artwork comes from a link or an upload")
        return cls(
            JobType.COLLECTION_ART,
            url,
            art_type=art_type,
            collection_id=collection_id,
            collection_title=title,
            upload_hash=upload_hash,
            poster_style=poster_style,
        )

    @classmethod
    def collection_theme(cls, collection_id: int, title: str, youtube_id: str) -> Self:
        """Target the theme of a media-server collection."""
        return cls(
            JobType.COLLECTION_THEME,
            youtube_id,
            collection_id=collection_id,
            collection_title=title,
        )

    @property
    def slot(self) -> AssetScope:
        """The asset slot this target writes, whatever its source."""
        return AssetScope(
            media_item_id=self.media_item_id,
            collection_id=self.collection_id,
            job_type=self.job_type,
            art_type=self.art_type,
            season_id=self.season_id,
        )


class QueuedJob(NamedTuple):
    """The download job a target was queued as."""

    job_id: str
    #: The job is new, rather than an active one reused.
    created: bool


def _apply_done(target: DownloadJob, *, now: datetime) -> None:
    target.status = JobStatus.DONE
    target.error_message = None
    target.progress_percent = 100
    target.completed_at = now


async def complete_running_job(
    database: Database,
    job: DownloadJob,
    write_assets: Callable[[AsyncSession, datetime], Awaitable[bool]] | None = None,
) -> bool:
    """Persist any asset updates and mark a running job done in one transaction.

    Returns ``False`` without committing when the stored job already left the
    ``RUNNING`` state or when *write_assets* declines the update.
    """
    now = utc_now()
    async with database.write_session() as session:
        stored = await DownloadJobRepository(session).get(job.id)
        if not stored or stored.status is not JobStatus.RUNNING:
            return False
        if write_assets is not None and not await write_assets(session, now):
            return False
        _apply_done(stored, now=now)
        session.add(stored)
    _apply_done(job, now=now)
    return True


@dataclass(slots=True)
class _Staged:
    """What one transaction did to the queue, acted on once it commits."""

    lanes: set[JobType] = field(default_factory=set[JobType])
    cancelled: list[TitledJob] = field(default_factory=list[TitledJob])
    #: Jobs a request queued, which someone waits on.
    waited_on: set[str] = field(default_factory=set[str])


class DownloadQueue:
    """The jobs features queue and cancel, and the ones in flight.

    Features change the queue inside their own transaction and call
    :meth:`committed` once it commits. The runner's workers :meth:`claim`
    jobs and :meth:`run` them here, so cancelling reaches a job wherever it is.
    """

    def __init__(self, *, events: DownloadEventPublisher, database: Database) -> None:
        self._database = database
        self._events = events
        self._wake = {lane: asyncio.Event() for lane in LANES}
        self._closed = False
        self._watches: set[DownloadWatch] = set()
        self._running: dict[str, asyncio.Task[None]] = {}
        self._saving: dict[str, asyncio.Task[bool]] = {}
        #: Pending jobs someone waits on, such as art chosen by hand: a lane
        #: claims them before the jobs a run queued, and their work goes
        #: ahead of the run's.
        self._waited_on: set[str] = set()

    @property
    def closed(self) -> bool:
        """Whether the queue refuses new jobs and hands out no more."""
        return self._closed

    def open(self) -> None:
        """Accept and hand out jobs."""
        self._closed = False

    def close(self) -> None:
        """Refuse new jobs and hand out no more."""
        self._closed = True

    def _staged(self, session: AsyncSession) -> _Staged:
        return session.info.setdefault(self, _Staged())

    async def queue_job(
        self, session: AsyncSession, target: JobTarget, *, supersede: bool = True
    ) -> QueuedJob:
        """Add a job for *target* to the caller's transaction.

        An active job for the same source is reused; one for another source is
        cancelled, unless *supersede* is off and it is reused instead. Call
        :meth:`committed` once the transaction commits.

        Raises:
            ConflictError: When the queue is closed.
            ValueError: When a season slot names a season of another item.
        """
        if self._closed:
            raise ConflictError("Downloads are stopping")
        if (
            target.season_id is not None
            and target.media_item_id is not None
            and not await SeasonRepository(session).get_for_item(
                target.season_id, target.media_item_id
            )
        ):
            raise ValueError("Season does not belong to the media item")

        repository = DownloadJobRepository(session)
        active = await repository.list_active_with_titles(scope=target.slot)
        for existing, _ in active:
            same = (
                existing.target_url,
                existing.upload_hash,
                existing.poster_style,
            ) == (
                target.target_url,
                target.upload_hash,
                target.poster_style,
            )
            if same or not supersede:
                return QueuedJob(existing.id, created=False)

        self._cancel(session, active)
        job = repository.create(created_at=utc_now(), **asdict(target))
        await session.flush()
        staged = self._staged(session)
        staged.lanes.add(_LANE_OF[target.job_type])
        if someone_waits():
            staged.waited_on.add(job.id)
        return QueuedJob(job.id, created=True)

    async def cancel_assets(self, session: AsyncSession, scope: AssetScope) -> None:
        """Cancel the active jobs writing *scope* in the caller's transaction.

        Call :meth:`committed` once the transaction commits.
        """
        self._cancel(
            session,
            await DownloadJobRepository(session).list_active_with_titles(scope=scope),
        )

    async def cancel_items(
        self,
        session: AsyncSession,
        item_ids: Collection[int],
        job_types: Collection[JobType],
    ) -> None:
        """Cancel the active jobs of *job_types* for any of *item_ids*.

        Call :meth:`committed` once the transaction commits.
        """
        ids = set(item_ids)
        rows = await DownloadJobRepository(session).list_active_with_titles()
        self._cancel(
            session,
            [
                row
                for row in rows
                if row.job.media_item_id in ids and row.job.job_type in job_types
            ],
        )

    def _cancel(self, session: AsyncSession, rows: list[TitledJob]) -> None:
        DownloadJobRepository(session).cancel((job for job, _ in rows), now=utc_now())
        self._staged(session).cancelled.extend(rows)

    async def committed(self, session: AsyncSession) -> None:
        """Act on the jobs *session* queued or cancelled, after it committed."""
        staged: _Staged | None = session.info.pop(self, None)
        if staged is None:
            return
        self._waited_on |= staged.waited_on
        await self._finish_cancelling(staged.cancelled)
        for lane in staged.lanes:
            self._wake[lane].set()

    async def _finish_cancelling(self, cancelled: Sequence[TitledJob]) -> None:
        """Stop committed cancellations' tasks, then report how they ended."""
        if not cancelled:
            return

        tasks: list[Awaitable[object]] = []
        for job, _ in cancelled:
            self._waited_on.discard(job.id)
            task = self._running.get(job.id)
            if task is not None and not task.done():
                task.cancel()
                tasks.append(task)
        if tasks:
            await asyncio.gather(
                *(asyncio.shield(task) for task in tasks), return_exceptions=True
            )

        for job, title in cancelled:
            self.settle(job.id, "the download was cancelled", cancelled=True)
            await self._events.publish(job, DownloadStatus.CANCELLED, title=title)

    async def interrupt_active(self) -> None:
        """Cancel every queued and running job, as one a restart interrupted."""
        async with self._database.write_session() as session:
            repository = DownloadJobRepository(session)
            cancelled = await repository.list_active_with_titles()
            repository.cancel(
                (job for job, _ in cancelled), now=utc_now(), error=INTERRUPTED_MESSAGE
            )

        for job, title in cancelled:
            self.settle(job.id, INTERRUPTED_MESSAGE, cancelled=True)
            await self._events.publish(
                job, DownloadStatus.CANCELLED, title=title, error=INTERRUPTED_MESSAGE
            )

    @contextmanager
    def watch(self) -> Generator[DownloadWatch]:
        """Follow the jobs queued through the watch, for as long as it is held."""
        watch = DownloadWatch()
        self._watches.add(watch)
        try:
            yield watch
        finally:
            self._watches.discard(watch)

    async def cancel_jobs(self, job_ids: Iterable[str]) -> None:
        """Cancel pending or running download jobs by ID.

        A job already saving its file or upload finishes instead.
        """
        ids = set(job_ids)
        if not ids:
            return

        active: list[TitledJob] = []
        async with self._database.write_session() as session:
            repository = DownloadJobRepository(session)
            for batch in batched(ids, CHUNK_SIZE, strict=False):
                active += await repository.list_active_with_titles(job_ids=batch)
            # Classify without yielding: a download can start saving while the
            # queries above are awaiting the database.
            saving = [
                save
                for job, _ in active
                if (save := self._saving.get(job.id)) is not None
            ]
            cancelled = [row for row in active if row.job.id not in self._saving]
            repository.cancel((job for job, _ in cancelled), now=utc_now())
        if saving:
            await asyncio.gather(
                *(asyncio.shield(save) for save in saving), return_exceptions=True
            )
        await self._finish_cancelling(cancelled)

    async def cancel_watch(self, watch: DownloadWatch) -> None:
        """Cancel all unsettled download jobs tracked by this watch."""
        await self.cancel_jobs(watch.active_job_ids)

    def settle(
        self,
        job_id: str,
        error: str | None = None,
        *,
        unchanged: bool = False,
        cancelled: bool = False,
        uploaded: bool = False,
    ) -> None:
        """Tell whoever is watching how one job ended.

        The first outcome a job reports wins: a settled job is no longer
        tracked, so the backstop in :meth:`run` speaks only for one that
        ended without saying anything.
        """
        for watch in self._watches:
            watch.settle(
                job_id,
                error,
                unchanged=unchanged,
                cancelled=cancelled,
                uploaded=uploaded,
            )

    async def snapshot_events(self) -> list[DownloadJobEvent]:
        """Return every queued and running download, for reconnect snapshots."""
        async with self._database.read_session() as session:
            jobs = await DownloadJobRepository(session).list_active_with_titles()
        return self._events.snapshot_from_jobs(jobs)

    async def claim(self, lane: JobType) -> str | None:
        """Claim the next pending job of *lane*, sleeping until a commit adds one.

        An idle lane makes no query until it is woken. After a claim the lane
        stays awake, so the next call looks again: more may be pending.

        Returns:
            The claimed job's ID, or ``None`` once the queue is closed.
        """
        wake = self._wake[lane]
        while not self._closed:
            await wake.wait()
            wake.clear()
            async with self._database.write_session() as session:
                job_id = await DownloadJobRepository(session).claim_pending(
                    LANES[lane], first=self._waited_on
                )
            if self._closed:
                return None
            if job_id is not None:
                wake.set()
                return job_id
        return None

    async def run(self, job_id: str, work: Callable[[str], Awaitable[None]]) -> None:
        """Run a claimed job's *work* where :meth:`cancel_jobs` can stop it.

        Whoever watches the job hears how it ended, even when it was cancelled
        before it started or ended without saying. A cancelled job ends here;
        a cancelled caller is cancelled still.
        """
        task = asyncio.create_task(self._settled(job_id, work))
        self._running[job_id] = task
        try:
            await task
        except asyncio.CancelledError:
            current = asyncio.current_task()
            if current is not None and current.cancelling():
                raise
        finally:
            self._running.pop(job_id, None)

    async def _settled(
        self, job_id: str, work: Callable[[str], Awaitable[None]]
    ) -> None:
        try:
            if job_id in self._waited_on:
                with waited_on():
                    await work(job_id)
            else:
                await work(job_id)
        except asyncio.CancelledError:
            self.settle(job_id, "the download was cancelled", cancelled=True)
            raise
        finally:
            self._waited_on.discard(job_id)
            self.settle(job_id, "the download did not run")

    async def save(self, job_id: str, save: Coroutine[Any, Any, bool]) -> bool:
        """Run a job's file write or upload to the end, even when cancelled.

        :meth:`cancel_jobs` waits for a job that is saving rather than cancel
        it. A cancellation that arrives meanwhile is raised once the save
        settled, so its outcome is recorded and announced first.
        """
        task = asyncio.create_task(save)
        self._saving[job_id] = task
        cancelled = False
        try:
            while not task.done():
                try:
                    await asyncio.shield(task)
                except asyncio.CancelledError:
                    cancelled = True
            saved = task.result()
        finally:
            self._saving.pop(job_id, None)
        if cancelled:
            raise asyncio.CancelledError
        return saved
