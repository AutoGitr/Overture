"""DownloadJob model - tracks art and theme download jobs."""

lazy import uuid
lazy from datetime import datetime
lazy from typing import Any, ClassVar, Optional

lazy from sqlmodel import CheckConstraint, Field, Index, Relationship, SQLModel

lazy from overture.db.columns import enum_type, typed_columns
lazy from overture.db.models.media_collection import MediaCollection
lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.models.season import Season
lazy from overture.domain import ArtType, CollectionPosterStyle, JobStatus, JobType


def _uuid() -> str:
    """Return a new UUID string for job IDs."""
    return str(uuid.uuid4())


class DownloadJob(SQLModel, table=True):
    """A queued, running or finished artwork or theme download."""

    __tablename__: ClassVar[Any] = "download_jobs"
    __table_args__ = (
        CheckConstraint(
            "(media_item_id IS NOT NULL) + (collection_id IS NOT NULL) = 1",
            name="ck_download_jobs_owner",
        ),
        CheckConstraint(
            "season_id IS NULL OR media_item_id IS NOT NULL",
            name="ck_download_jobs_season",
        ),
        Index(
            "ix_download_jobs_active_equivalent",
            "media_item_id",
            "job_type",
            "art_type",
            "target_url",
            "season_id",
            "status",
        ),
        Index("ix_download_jobs_status_created", "status", "created_at"),
    )

    id: str = Field(default_factory=_uuid, primary_key=True)
    media_item_id: int | None = Field(
        default=None,
        foreign_key="media_items.id",
        ondelete="CASCADE",
        index=True,
        nullable=True,
    )
    job_type: JobType = Field(sa_type=enum_type(JobType))
    art_type: ArtType | None = Field(default=None, sa_type=enum_type(ArtType))
    target_url: str | None = None
    #: An art job's source when it is an uploaded image in the image cache.
    upload_hash: str | None = None
    season_id: int | None = Field(
        default=None,
        foreign_key="seasons.id",
        ondelete="CASCADE",
    )
    collection_id: int | None = Field(
        default=None, foreign_key="media_collections.id", ondelete="CASCADE", index=True
    )
    collection_title: str | None = None
    #: Which OvertureDB poster a collection poster link is contributed as.
    poster_style: CollectionPosterStyle | None = Field(
        default=None, sa_type=enum_type(CollectionPosterStyle)
    )
    status: JobStatus = Field(
        default=JobStatus.PENDING,
        sa_type=enum_type(JobStatus),
        index=True,
    )
    progress_percent: float = Field(default=0.0)
    error_message: str | None = None
    created_at: datetime = Field(nullable=False)
    completed_at: datetime | None = None

    media_item: Optional["MediaItem"] = Relationship(
        back_populates="download_jobs",
        sa_relationship_kwargs={"lazy": "raise"},
    )
    season: Optional["Season"] = Relationship(
        back_populates="download_jobs",
        sa_relationship_kwargs={"lazy": "raise"},
    )
    collection: Optional["MediaCollection"] = Relationship(
        back_populates="download_jobs",
        sa_relationship_kwargs={"lazy": "raise"},
    )


typed_columns(DownloadJob)
