"""The entry a job writes to its progress log, as clients and the log read it.

Each entry says what happened to one target, and why: ``<Outcome> <target> -
<reason>``. Entries travel as structured values, so the web UI styles a row
from its outcome rather than by parsing text, and the container log writes the
same entry as one line at the outcome's level.
"""

lazy import logging
lazy from dataclasses import dataclass
lazy from datetime import datetime

lazy from pydantic import Field

lazy from overture.domain import JobOutcome
lazy from overture.schemas.base import PublicText, StrictBaseModel

#: Changes to the library and findings are info; routine confirmations and
#: steps on the way to an outcome are debug; a failed target is a warning, as
#: the run carries on. The download service logs each file it writes, so a
#: run's ``Downloaded`` entry, which mirrors that write, stays at debug.
_LOG_LEVELS: frozendict[JobOutcome, int] = frozendict(
    {
        JobOutcome.STARTED: logging.DEBUG,
        JobOutcome.ADDED: logging.INFO,
        JobOutcome.UPDATED: logging.INFO,
        JobOutcome.UNCHANGED: logging.DEBUG,
        JobOutcome.REMOVED: logging.INFO,
        JobOutcome.QUEUED: logging.DEBUG,
        JobOutcome.DOWNLOADED: logging.DEBUG,
        JobOutcome.ADOPTED: logging.DEBUG,
        JobOutcome.MATCHED: logging.DEBUG,
        JobOutcome.MISMATCH: logging.INFO,
        JobOutcome.CHECKED: logging.DEBUG,
        JobOutcome.NO_MATCH: logging.DEBUG,
        JobOutcome.SKIPPED: logging.DEBUG,
        JobOutcome.ERROR: logging.WARNING,
    }
)


class JobLogEntry(StrictBaseModel):
    """One entry of a job's progress log: what happened to a target, and why."""

    outcome: JobOutcome
    target: str
    reason: PublicText
    at: datetime = Field(description="When the job wrote the entry.")
    server_id: int | None = Field(
        default=None,
        description="The database's number of the media server the entry is "
        "about; none for an entry about no single server.",
    )
    server: str | None = Field(
        default=None,
        description="The MEDIA_SERVERS name of that server when the entry was written.",
    )
    count: int = Field(
        default=1,
        ge=1,
        description="How many targets the entry is about; one entry can sum up "
        "several that share an outcome and reason.",
    )

    @property
    def log_level(self) -> int:
        """The container log level the entry's outcome is written at."""
        return _LOG_LEVELS[self.outcome]

    def format(self) -> str:
        """Return the entry as the line the container log writes for it."""
        prefix = f"[{self.server}] " if self.server else ""
        return f"{prefix}{self.outcome} {self.target} - {self.reason}"


@dataclass(frozen=True, slots=True)
class LogServer:
    """The media server a log entry is about."""

    #: The database's number of the server.
    id: int
    #: Its MEDIA_SERVERS name.
    name: str

    def on(self, entry: JobLogEntry) -> JobLogEntry:
        """Return *entry* as about this server."""
        return entry.model_copy(update={"server_id": self.id, "server": self.name})
