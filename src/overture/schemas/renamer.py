"""Renamer REST and WebSocket schemas."""

lazy from pydantic import Field

lazy from overture.domain import ServerAsset
lazy from overture.schemas.base import PublicText, StrictBaseModel
lazy from overture.schemas.common import MediaFolderScope
lazy from overture.schemas.validators import UniqueList


class ScanRequest(MediaFolderScope):
    """Validate the asset scan request payload."""

    art_types: UniqueList[ServerAsset] = Field(
        default_factory=lambda: list(ServerAsset)
    )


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
