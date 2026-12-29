"""Shared public schema primitives."""

lazy from enum import StrEnum
lazy from typing import Literal, Self

lazy from pydantic import Field, model_validator

lazy from overture.schemas.base import PositiveId, PublicText, StrictBaseModel
lazy from overture.schemas.validators import UniqueList


class MediaFolderScope(StrictBaseModel):
    """Media folders a folder-based job visits: chosen roots or chosen items."""

    movie_folders: list[str] = Field(default_factory=list[str])
    show_folders: list[str] = Field(default_factory=list[str])
    item_ids: UniqueList[PositiveId] | None = Field(
        default=None,
        description="Visit these items' folders instead of the selected roots.",
    )

    @model_validator(mode="after")
    def validate_scope(self) -> Self:
        """Explicit items replace roots; an empty list never means all items."""
        if self.item_ids is not None:
            if self.movie_folders or self.show_folders:
                raise ValueError("Select either folders or item_ids")
            if not self.item_ids:
                raise ValueError("item_ids must include at least one item")
        return self


class Status(StrEnum):
    """What a command did."""

    OK = "ok"
    STARTED = "started"
    ALREADY_RUNNING = "already_running"
    STOPPING = "stopping"
    NOT_RUNNING = "not_running"
    QUEUED = "queued"
    CLEARED = "cleared"
    DELETED = "deleted"
    DISABLED = "disabled"


class StatusResponse(StrictBaseModel):
    """What a command did."""

    status: Status

    @classmethod
    def start(cls, *, started: bool) -> Self:
        """Say whether a job started, or was already running."""
        return cls(status=Status.STARTED if started else Status.ALREADY_RUNNING)

    @classmethod
    def stop(cls, *, stopping: bool) -> Self:
        """Say whether a running job was asked to stop, or none was running."""
        return cls(status=Status.STOPPING if stopping else Status.NOT_RUNNING)


class Monitored(StrictBaseModel):
    """Whether an item or collection is monitored."""

    monitored: bool


class SaveSelectionResponse(StrictBaseModel):
    """A recorded selection and the download job that fetches it.

    An item without a local folder downloads nothing, so its selection is
    only recorded (``selected``) and carries no job.
    """

    job_id: str | None
    status: Literal["enqueued", "existing", "selected"]


class ErrorResponse(StrictBaseModel):
    """The body of every failed request."""

    detail: PublicText


class ValidationIssue(StrictBaseModel):
    """Where a request failed validation, and why; never the value it sent."""

    loc: list[str | int]
    msg: PublicText
    type: str


class ValidationErrorResponse(StrictBaseModel):
    """The body of a request that failed validation."""

    detail: list[ValidationIssue]
