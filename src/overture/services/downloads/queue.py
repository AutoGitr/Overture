"""What a download job targets, and queuing one inside the caller's transaction."""

lazy from collections.abc import Awaitable, Callable
lazy from dataclasses import asdict, dataclass, field
lazy from datetime import datetime
lazy from typing import Self

lazy from sqlmodel.ext.asyncio.session import AsyncSession

lazy from ...db.models.download_job import DownloadJob
lazy from ...db.session import Database
lazy from ...domain import (
    ArtType,
    AssetScope,
    CollectionPosterStyle,
    JobStatus,
    JobType,
)
lazy from ...repositories.downloads import DownloadJobRepository
lazy from ...repositories.seasons import SeasonRepository
lazy from ...utils.time import utc_now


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


@dataclass(slots=True, frozen=True, kw_only=True)
class StagedJob:
    """The job a target was staged as."""

    job_id: str
    #: The job is new, rather than an active one reused.
    created: bool
    #: The jobs it cancelled, each with its title.
    cancelled: list[tuple[DownloadJob, str]] = field(
        default_factory=list[tuple[DownloadJob, str]]
    )


async def add_job(
    session: AsyncSession, target: JobTarget, *, supersede: bool = True
) -> StagedJob:
    """Stage a job for *target* unless its slot already has one for it.

    An active job for the same source is reused. A job for another source is
    cancelled in favour of this one, or reused without *supersede*.

    Raises:
        ValueError: When a season slot names a season of another item.
    """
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
        same = (existing.target_url, existing.upload_hash, existing.poster_style) == (
            target.target_url,
            target.upload_hash,
            target.poster_style,
        )
        if same or not supersede:
            return StagedJob(job_id=existing.id, created=False)

    now = utc_now()
    repository.cancel((job for job, _ in active), now=now)
    job = repository.create(created_at=now, **asdict(target))
    await session.flush()
    return StagedJob(job_id=job.id, created=True, cancelled=active)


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
