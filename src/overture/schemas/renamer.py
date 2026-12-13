"""Renamer REST and WebSocket schemas."""

lazy from datetime import datetime
lazy from enum import StrEnum

lazy from pydantic import Field

lazy from overture.domain import ServerAsset
lazy from overture.schemas.base import PublicText, StrictBaseModel
lazy from overture.schemas.common import JobEnvelope, MediaFolderScope
lazy from overture.schemas.validators import UniqueList


class ScanRequest(MediaFolderScope):
    """Validate the asset scan request payload."""

    art_types: UniqueList[ServerAsset] = Field(
        default_factory=lambda: list(ServerAsset)
    )


class RenameItem(StrictBaseModel):
    """One asset rename request."""

    current_path: str = ""
    suggested_path: str = ""


class RenameRequest(StrictBaseModel):
    """Validate the asset rename request payload."""

    renames: list[RenameItem]
    snapshot_finished_at: datetime


class DeleteRequest(StrictBaseModel):
    """Files a scan listed, to delete."""

    paths: UniqueList[str]
    snapshot_finished_at: datetime


class AssetIssue(StrictBaseModel):
    """One misnamed asset issue detected by an asset scan."""

    folder: str
    current_path: str
    current_filename: str
    suggested_path: str
    suggested_filename: str
    type: ServerAsset
    conflict: bool = Field(
        description="Another file holds the slot, or is suggested for it instead."
    )
    width: int
    height: int
    conflict_with: str | None = Field(
        default=None, description="The file the suggestion conflicts with."
    )
    season_num: int | None = None
    potential_false_positive: bool = Field(
        description="Only the file's shape suggests this slot; its name does not.",
    )
    renamed: bool | None = None
    deleted: bool | None = None
    rename_error: PublicText | None = None


class RenamerProgressEvent(JobEnvelope):
    """WebSocket payload for asset scan lifecycle events."""

    results_total: int | None = None
    total_folders: int | None = None
    issues_found: int | None = None
    results_found: int | None = None
    issues: list[AssetIssue] | None = None


class RenameStatus(StrEnum):
    """What happened to one file an asset rename was asked to move."""

    RENAMED = "renamed"
    #: Another file already holds the suggested name.
    CONFLICT = "conflict"
    ERROR = "error"


class AssetRenameResult(StrictBaseModel):
    """What renaming one file came to."""

    current_path: str
    suggested_path: str | None = None
    status: RenameStatus
    reason: PublicText | None = None


class AssetRenameResponse(StrictBaseModel):
    """What renaming each file came to."""

    results: list[AssetRenameResult]


class DeleteStatus(StrEnum):
    """What happened to one file an asset delete was asked to remove."""

    DELETED = "deleted"
    ERROR = "error"


class AssetDeleteResult(StrictBaseModel):
    """What deleting one file came to."""

    current_path: str
    status: DeleteStatus
    reason: PublicText | None = None


class AssetDeleteResponse(StrictBaseModel):
    """What deleting each file came to."""

    results: list[AssetDeleteResult]
