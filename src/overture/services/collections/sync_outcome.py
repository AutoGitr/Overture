"""What one collection's sync did on each media server, as its job log tells it."""

lazy from dataclasses import dataclass, field

lazy from overture.db.models.media_collection import CollectionCopy
lazy from overture.domain import JobOutcome
lazy from overture.jobs.progress_log import Report
lazy from overture.media_servers.errors import MediaServerError
lazy from overture.media_servers.registry import ProviderRegistry, log_server


def _titles(count: int) -> str:
    return f"{count} title{'' if count == 1 else 's'}"


@dataclass(slots=True)
class CopyChange:
    """What a sync did to one server collection of a collection."""

    #: The database's number of its server.
    server_id: int
    #: The libraries whose members it holds.
    library_ids: tuple[str, ...]
    #: The sync made it.
    created: bool = False
    #: Members the sync put in and took out.
    added: int = 0
    removed: int = 0
    #: How many members it holds after the sync.
    held: int = 0
    #: Why the sync deleted it; ``None`` while it stays.
    deleted: str | None = None
    #: There is none, as no title in its libraries meets the rule.
    absent: bool = False
    #: Why its server refused the sync; ``None`` when it took it.
    error: str | None = None

    def entry(self, libraries: str) -> tuple[JobOutcome, str]:
        """The outcome and reason of the change, *libraries* naming where it is."""
        if self.error is not None:
            return JobOutcome.ERROR, f"not synced in {libraries}: {self.error}"
        if self.deleted is not None:
            return JobOutcome.REMOVED, f"deleted from {libraries}: {self.deleted}"
        if self.absent:
            return JobOutcome.SKIPPED, (
                f"not created in {libraries}: no title there meets its rule"
            )
        if self.created:
            return JobOutcome.ADDED, f"created in {libraries} with {_titles(self.held)}"
        if self.added or self.removed:
            return JobOutcome.UPDATED, (
                f"{self.added} added and {self.removed} removed in {libraries}, "
                f"leaving {_titles(self.held)}"
            )
        return JobOutcome.UNCHANGED, (
            f"holds the same {_titles(self.held)} in {libraries}"
        )


@dataclass(slots=True)
class SyncOutcome:
    """What one collection's sync did, server collection by server collection."""

    changes: list[CopyChange] = field(default_factory=list[CopyChange])
    #: Why the sync left the collection as it was, or off every server.
    held_back: str | None = None
    #: The sync left the servers' copies as they were.
    skipped: bool = False
    #: The collection is off the servers, below its minimum or out of season.
    withheld: bool = False
    #: The steps after membership that failed, each with why.
    failed_steps: list[str] = field(default_factory=list[str])
    #: The names of the libraries its changes name, by ID.
    library_names: dict[str, str] = field(default_factory=dict[str, str])

    @property
    def errors(self) -> str | None:
        """Why servers refused their copies' sync and steps failed, if any did."""
        return "; ".join([*self.refused().values(), *self.failed_steps]) or None

    def refused(self) -> dict[tuple[str, ...], str]:
        """Why servers refused their copy's sync, by the libraries it holds."""
        return {
            change.library_ids: change.error
            for change in self.changes
            if change.error is not None
        }

    def failed(self, copy: CollectionCopy, exc: MediaServerError) -> None:
        """Record that its server refused *copy*'s sync, in the entry it has."""
        change = next(
            (held for held in self.changes if held.library_ids == copy.library_ids),
            None,
        )
        if change is None:
            change = CopyChange(copy.server_id, copy.library_ids)
            self.changes.append(change)
        change.error = change.error or str(exc)

    def deleted(self, copy: CollectionCopy, reason: str) -> None:
        """Record *copy* deleted from its server for *reason*."""
        self.changes.append(
            CopyChange(copy.server_id, copy.library_ids, deleted=reason)
        )

    async def report(
        self,
        report: Report,
        title: str,
        registry: ProviderRegistry,
    ) -> None:
        """Write an entry for each server collection it touched and step that failed."""
        for change in self.changes:
            outcome, reason = change.entry(
                ", ".join(self.library_names.get(i, i) for i in change.library_ids)
            )
            await report(
                outcome,
                title,
                reason,
                finished=False,
                server=log_server(registry.get(change.server_id)),
            )
        for reason in self.failed_steps:
            await report(JobOutcome.ERROR, title, reason, finished=False)
        if self.held_back is not None:
            await report(JobOutcome.SKIPPED, title, self.held_back, finished=False)
