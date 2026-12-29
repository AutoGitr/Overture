"""Audit REST schemas."""

lazy from enum import StrEnum
lazy from typing import Literal

lazy from pydantic import Field

lazy from overture.domain import ArtType, JobOutcome, MediaType, ServerAsset
lazy from overture.schemas.base import PublicText, StrictBaseModel
lazy from overture.schemas.common import MediaFolderScope
lazy from overture.schemas.job_log import LogServer
lazy from overture.schemas.validators import UniqueList


class AuditRequest(MediaFolderScope):
    """Validate the audit request payload."""

    art_types: UniqueList[ArtType] = Field(default_factory=lambda: list(ArtType))
    check_themes: bool = True
    #: Compare the images and themes Overture holds for collections with the server's.
    check_collections: bool = False


class AuditStatus(StrEnum):
    """What an audit found when it compared one local file with the server."""

    PHASH_MATCH = "phash_match"
    PHASH_MISMATCH = "phash_mismatch"
    SERVER_MISSING = "server_missing"
    THEME_MATCH = "theme_match"
    THEME_MISMATCH = "theme_mismatch"
    THEME_SERVER_MISSING = "theme_server_missing"
    THEME_UNKNOWN = "theme_unknown"
    LOCAL_MISSING = "local_missing"
    UNRESOLVED_SERVER_ID = "unresolved_server_id"
    ERROR = "error"

    @property
    def label(self) -> str:
        """How the finding is named in the audit's results."""
        return {
            "phash_match": "d=0 Match",
            "phash_mismatch": "Mismatch",
            "local_missing": "Local missing",
            "server_missing": "Server missing",
            "unresolved_server_id": "No Server ID",
            "theme_match": "Theme match",
            "theme_mismatch": "Theme mismatch",
            "theme_server_missing": "Theme missing",
            "theme_unknown": "Theme unknown",
            "error": "Error",
        }[self.value]

    @property
    def outcome(self) -> JobOutcome:
        """The outcome the audit's progress log reports for this finding."""
        return _AUDIT_OUTCOMES[self]

    @property
    def matched(self) -> bool:
        """Whether the server shows exactly the local file, so nothing needs fixing."""
        return self.outcome is JobOutcome.MATCHED


_AUDIT_OUTCOMES: frozendict[AuditStatus, JobOutcome] = frozendict(
    {
        AuditStatus.PHASH_MATCH: JobOutcome.MATCHED,
        AuditStatus.THEME_MATCH: JobOutcome.MATCHED,
        AuditStatus.PHASH_MISMATCH: JobOutcome.MISMATCH,
        AuditStatus.THEME_MISMATCH: JobOutcome.MISMATCH,
        AuditStatus.SERVER_MISSING: JobOutcome.MISMATCH,
        AuditStatus.THEME_SERVER_MISSING: JobOutcome.MISMATCH,
        AuditStatus.LOCAL_MISSING: JobOutcome.SKIPPED,
        AuditStatus.UNRESOLVED_SERVER_ID: JobOutcome.SKIPPED,
        AuditStatus.THEME_UNKNOWN: JobOutcome.SKIPPED,
        AuditStatus.ERROR: JobOutcome.ERROR,
    }
)


class AuditResult(StrictBaseModel):
    """One audit result row sent over WebSocket."""

    kind: Literal["art", "theme"]
    #: The item compared, or the collection; exactly one is set.
    item_id: int | None = None
    collection_id: int | None = None
    season_id: int | None = None
    #: With the season's number, where Overture shows the item; none for a
    #: collection or an item that is gone.
    media_type: MediaType | None = None
    season_num: int | None = None
    art_type: ServerAsset
    status: AuditStatus
    title: str
    local_path: str | None = None
    server_image_present: bool | None = None
    hamming: int | None = None
    reason: PublicText | None = None
    local_duration: float | None = None
    server_duration: float | None = None
    #: The database's number of the server compared, and its name.
    server_id: int | None = None
    server: str | None = None
    server_item_id: str | None = None
    theme_id: str | None = None
    refreshed: bool | None = Field(
        default=None,
        description="A fix ran and the media server now matches the local file.",
    )
    refresh_error: PublicText | None = Field(
        default=None,
        description="Why the last fix failed, or how the server still differs.",
    )

    @property
    def log_server(self) -> LogServer | None:
        """The server compared, as the job log names it."""
        if self.server_id is None or self.server is None:
            return None
        return LogServer(self.server_id, self.server)
