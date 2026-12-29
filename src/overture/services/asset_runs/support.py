"""The effects of an Assets run on the database and the download queue."""

lazy import asyncio
lazy from collections.abc import AsyncGenerator, Callable, Sequence
lazy from contextlib import asynccontextmanager

lazy from sqlmodel import update

lazy from overture.db.ledger import read_asset, selection
lazy from overture.db.models.media_collection import MediaCollection
lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.models.season import Season
lazy from overture.db.session import Database, id_in
lazy from overture.db.stored import stored_id
lazy from overture.domain import JobOutcome
lazy from overture.jobs.runner import ManagedJob
lazy from overture.services.downloads.queue import (
    Download,
    DownloadQueue,
    JobTarget,
    QueuedJob,
)
lazy from overture.services.downloads.targets import Target
lazy from overture.utils.locks import KeyedLock
lazy from overture.utils.time import utc_now


async def queue_download(
    target: Target,
    download: JobTarget,
    *,
    downloads: DownloadQueue,
    asset_locks: KeyedLock[int | str],
    database: Database,
) -> QueuedJob | None:
    """Queue the download that fills *target* in a transaction of its own.

    Returns:
        ``None`` when the slot's selection changed since the run read *target*,
        or its owner left the library: the run's choice never supersedes a
        newer one.
    """
    async with (
        asset_locks.acquire(download.lock_key),
        database.write_session() as session,
    ):
        owner = await session.get(type(target.owner), stored_id(target.owner))
        if owner is None or selection(read_asset(owner, target.kind)) != selection(
            target.asset
        ):
            return None
        title = (target.collection or target.title).title
        return downloads.queue_job(session, download, title)


async def record_checks(targets: Sequence[Target], *, database: Database) -> None:
    """Stamp the owners of *targets*, and their titles, as checked now."""
    owners = [
        *(target.owner for target in targets),
        *(target.title for target in targets if target.collection is None),
    ]
    now = utc_now()
    async with database.write_session() as session:
        for model in (MediaItem, Season, MediaCollection):
            ids = {stored_id(owner) for owner in owners if type(owner) is model}
            await session.exec(
                update(model).where(id_in(model.id, ids)).values(last_matched_at=now)
            )


@asynccontextmanager
async def report_downloads(
    job: ManagedJob, downloads: DownloadQueue
) -> AsyncGenerator[Callable[[Download, str], None]]:
    """Yield what follows a download queued for a target, reporting how it ends.

    Leaving the context says matching is over. It then waits until the last
    download ended, so completion means every file is on disk, identical
    already, or reported as failed. A stopped run cancels its downloads.
    """
    queued: list[Download] = []
    reports: list[asyncio.Task[None]] = []
    stopped = False

    async def report(download: Download, target: str) -> None:
        await asyncio.wait([download.ended])
        outcome, reason = download.ended.result()
        job.settled += 1
        # What a stop cancelled is not the run's to list one by one.
        if outcome is not JobOutcome.SKIPPED or not stopped:
            await job.report(outcome, target, reason, finished=False)

    def follow(download: Download, target: str) -> None:
        queued.append(download)
        reports.append(asyncio.create_task(report(download, target)))

    async def stop() -> None:
        nonlocal stopped
        stopped = True
        await downloads.stop(queued)

    try:
        try:
            yield follow
        except asyncio.CancelledError:
            await stop()
            raise
        finally:
            ended = asyncio.gather(*reports)
            try:
                await asyncio.shield(ended)
            except asyncio.CancelledError:
                await stop()
                await ended
                raise
    finally:
        for task in reports:
            task.cancel()
        await asyncio.gather(*reports, return_exceptions=True)
