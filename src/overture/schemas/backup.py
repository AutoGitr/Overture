"""Backup REST and WebSocket schemas."""

lazy from datetime import datetime
lazy from typing import Annotated

lazy from pydantic import Field

lazy from overture.schemas.base import StrictBaseModel
lazy from overture.schemas.common import JobEnvelope
lazy from overture.schemas.validators import CronExpression

#: The most backups one retention rule may keep.
BACKUP_KEEP_MAX = 365


class BackupRetention(StrictBaseModel):
    """Which backups survive pruning; a backup that any rule keeps is kept.

    ``latest`` keeps the newest backups outright, so the backup just taken is
    never pruned. Each period rule keeps the newest backup of each of that
    many most recent days, ISO weeks or months that have one; 0 turns it off.
    ``upgrades`` keeps the backups taken before that many most recent
    upgrades, the only ones a downgrade can open; 0 turns it off.
    """

    latest: Annotated[int, Field(ge=1, le=BACKUP_KEEP_MAX)] = 3
    daily: Annotated[int, Field(ge=0, le=BACKUP_KEEP_MAX)] = 7
    weekly: Annotated[int, Field(ge=0, le=BACKUP_KEEP_MAX)] = 4
    monthly: Annotated[int, Field(ge=0, le=BACKUP_KEEP_MAX)] = 6
    upgrades: Annotated[int, Field(ge=0, le=BACKUP_KEEP_MAX)] = 3


class BackupScheduleUpdate(StrictBaseModel):
    """Validate partial backup schedule updates."""

    enabled: bool | None = None
    cron_expression: CronExpression | None = None
    retention: BackupRetention | None = None


class BackupCreatedResponse(StrictBaseModel):
    """The backup that was just written."""

    filename: str
    #: Backups the retention removed once this one was safely written.
    removed: list[str] = Field(default_factory=list[str])


class BackupFileInfo(StrictBaseModel):
    """One backup file entry."""

    filename: str
    size_bytes: int
    created_at: datetime


class BackupListResponse(StrictBaseModel):
    """Backup list response."""

    #: Where the server writes backups.
    directory: str
    backups: list[BackupFileInfo] = Field(default_factory=list[BackupFileInfo])


class BackupScheduleResponse(StrictBaseModel):
    """Backup schedule response."""

    enabled: bool
    cron_expression: str
    retention: BackupRetention
    next_run: datetime | None = None
    updated_at: datetime | None = None


class BackupJobEvent(JobEnvelope):
    """WebSocket payload for backup lifecycle events."""

    filename: str | None = None
    scheduled: bool | None = None
