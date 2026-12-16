"""Writing a job's progress log: one entry for each target, and why.

A user scanning a run finds what happened in the outcome and why in the
reason, on every row and in every job. The reason is a required argument
rather than an optional suffix: a target that was skipped without saying why
is the bug this module exists to prevent. The entry itself is
:class:`~overture.schemas.job_log.JobLogEntry`.
"""

lazy from collections import Counter, defaultdict
lazy from dataclasses import dataclass, field
lazy from typing import Any, Protocol

lazy from overture.domain import JobOutcome
lazy from overture.schemas.job_log import JobLogEntry, LogServer
lazy from overture.utils.time import utc_now

#: Outcomes that changed something or found something to fix; a completed run
#: with any of them has changes to announce.
CHANGE_OUTCOMES = frozenset(
    {
        JobOutcome.ADDED,
        JobOutcome.UPDATED,
        JobOutcome.REMOVED,
        JobOutcome.QUEUED,
        JobOutcome.DOWNLOADED,
        JobOutcome.ADOPTED,
        JobOutcome.MISMATCH,
    }
)


def asset_target(title: str, asset: str, *, collection: bool = False) -> str:
    """Name one asset of a title or collection, as every log names its targets.

    *asset* is the art type or ``theme``; a collection's is marked as one, so it
    never reads as the title of the same name.
    """
    return f"{title} ({'collection ' if collection else ''}{asset})"


def log_entry(
    outcome: JobOutcome,
    target: str,
    reason: str,
    *,
    server: LogServer | None = None,
    count: int = 1,
) -> JobLogEntry:
    """Return the entry for *count* targets and the reason for their outcome, now.

    *server* is the media server the entry is about, if it is about one.
    """
    entry = JobLogEntry(
        outcome=outcome, target=target, reason=reason, at=utc_now(), count=count
    )
    return server.on(entry) if server is not None else entry


class Report(Protocol):
    """Write one outcome for *count* targets: a run's log, or a bare count."""

    async def __call__(
        self,
        outcome: JobOutcome,
        target: str,
        reason: str,
        /,
        *,
        count: int = 1,
        finished: bool = True,
        server: LogServer | None = None,
    ) -> None:
        """Write *count* targets' *outcome*, with the media *server* it is about."""
        ...


@dataclass(slots=True)
class OutcomeCounts:
    """What a run's log entries add up to: the only counts a run reports.

    Lines are what a filtered log pages through; targets are what the run's
    totals, filters and notifications show, since one line can sum up several.
    """

    lines: int = 0
    by_outcome: Counter[JobOutcome] = field(default_factory=Counter[JobOutcome])
    targets: Counter[JobOutcome] = field(default_factory=Counter[JobOutcome])
    by_server: defaultdict[int, Counter[JobOutcome]] = field(
        default_factory=lambda: defaultdict(Counter[JobOutcome])
    )

    def add(self, entry: JobLogEntry) -> None:
        """Count one entry of the run's log."""
        self.lines += 1
        self.by_outcome[entry.outcome] += 1
        self.targets[entry.outcome] += entry.count
        if entry.server_id is not None:
            self.by_server[entry.server_id][entry.outcome] += 1

    async def report(
        self,
        outcome: JobOutcome,
        target: str,
        reason: str,
        /,
        *,
        count: int = 1,
        server: LogServer | None = None,
        **_: object,
    ) -> None:
        """Count an outcome where no run's log is written, as :class:`Report` does.

        A bare count tracks no progress, so it takes *finished* and drops it.
        """
        self.add(log_entry(outcome, target, reason, server=server, count=count))

    def payload(self) -> dict[str, Any]:
        """Return the counts as the ``log_*`` fields of a job event."""
        return {
            "log_total": self.lines,
            "log_outcomes": dict(self.by_outcome),
            "log_targets": dict(self.targets),
            "log_servers": {
                server: dict(outcomes) for server, outcomes in self.by_server.items()
            },
        }
