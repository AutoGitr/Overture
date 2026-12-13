"""Every kind of job Overture runs, and the lifecycle each one publishes."""

lazy from enum import StrEnum
lazy from typing import Literal

lazy from overture.domain import JobKind

INTERRUPTED_MESSAGE = "Interrupted by application restart or shutdown"

#: What clearing a run's result found: the result it named, a newer one, or none.
type SnapshotClearStatus = Literal["cleared", "stale", "empty"]

JOB_STREAMED_KEYS = frozenset({"issues", "results"})
JOB_INTERNAL_KEYS = JOB_STREAMED_KEYS | {
    "log",
    "job",
    "error",
    "started_at",
    "finished_at",
}


#: The kinds of run a notification rule can announce, in the order rules list them.
NOTIFIABLE_KINDS = tuple(kind for kind in JobKind if kind.notifiable)


class LifecycleStatus(StrEnum):
    """One step of a run's lifecycle, as its events name it."""

    STARTED = "started"
    PROGRESS = "progress"
    COMPLETED = "completed"
    STOPPED = "stopped"
    FAILED = "failed"

    @property
    def running(self) -> bool:
        """Whether the run is still going after this step."""
        return self in {LifecycleStatus.STARTED, LifecycleStatus.PROGRESS}

    @property
    def terminal(self) -> bool:
        """Whether this step ends the run."""
        return not self.running


class DownloadStatus(StrEnum):
    """One step of a queued download, as its events name it."""

    PENDING = "pending"
    STARTED = "started"
    PROGRESS = "progress"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"

    @property
    def running(self) -> bool:
        """Whether the download is being fetched or written."""
        return self in {DownloadStatus.STARTED, DownloadStatus.PROGRESS}
