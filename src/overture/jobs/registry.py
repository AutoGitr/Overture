"""Every job's slot, and the rule that one library operation runs at a time."""

lazy import asyncio
lazy from collections.abc import Callable, Iterator

lazy from overture.db.session import Database
lazy from overture.domain import JobKind
lazy from overture.jobs.results import interrupt_unfinished, latest_runs
lazy from overture.jobs.runner import JobBody
lazy from overture.jobs.slot import JobSlot
lazy from overture.schemas.jobs import JobEvent
lazy from overture.utils.errors import ConflictError
lazy from overture.utils.present import present
lazy from overture.ws.events import EventPublisher

#: Receives what a waiting run waits for, then ``None`` once it runs.
type WaitReporter = Callable[[str | None], None]

#: The operation each job that works through the library belongs to. Only one
#: runs at a time, in as many jobs as it has. Downloads stay outside: each
#: writes under its item's asset lock, which a sync takes too.
_LIBRARY_OPERATIONS = frozendict(
    {
        JobKind.SYNC: "sync",
        JobKind.ASSETS_ART: "assets",
        JobKind.ASSETS_THEMES: "assets",
        JobKind.RENAMER: "renamer",
        JobKind.AUDIT: "audit",
        JobKind.AUDIT_FIX: "audit",
    }
)


class Jobs:
    """The slot of every kind of job."""

    def __init__(self, publisher: EventPublisher, *, database: Database) -> None:
        self._database = database
        self._slots = {
            kind: JobSlot(kind, publisher, database=database) for kind in JobKind
        }

    def __getitem__(self, kind: JobKind) -> JobSlot:
        return self._slots[kind]

    def __iter__(self) -> Iterator[JobSlot]:
        return iter(self._slots.values())

    def _others(self, kind: JobKind) -> list[JobSlot]:
        """Return the running jobs of other operations, which keep *kind* out."""
        operation = _LIBRARY_OPERATIONS.get(kind)
        return [
            slot
            for slot in self._slots.values()
            if operation is not None
            and slot.running
            and _LIBRARY_OPERATIONS.get(slot.kind, operation) != operation
        ]

    def start(self, kind: JobKind, body: JobBody) -> bool:
        """Start a job now, returning ``False`` when one of its kind is running.

        Raises:
            ConflictError: While another library operation runs.
        """
        if others := self._others(kind):
            raise ConflictError(f"Wait for {_names(others)} to finish")
        return self._slots[kind].start(body) is not None

    async def run(
        self,
        kind: JobKind,
        body: JobBody,
        *,
        schedule: str | None,
        report: WaitReporter,
    ) -> JobEvent | None:
        """Run a job for a schedule once nothing is in its way, and await its end.

        Returns the run's terminal event, ``None`` if none could be stored. Its
        result is retired, as the schedule keeps a summary; only runs started
        by hand keep theirs until cleared or replaced. *schedule* is the saved
        schedule the run is named after. Cancelling the caller leaves a started
        run going.
        """
        slot = self._slots[kind]
        while in_the_way := [*self._others(kind), *([slot] if slot.running else [])]:
            report(_names(in_the_way))
            await in_the_way[0].wait_idle()
        task = present(slot.start(body, schedule=schedule), "A free slot's run")
        report(None)
        await asyncio.wait([task])
        ended = None if task.cancelled() else task.result()
        if ended is not None:
            await slot.clear(ended.run_id)
        return ended

    async def resume(self) -> None:
        """End the runs the last process left unfinished, and show each last result."""
        await interrupt_unfinished(self._database)
        for kind, run in (await latest_runs(self._database)).items():
            self._slots[kind].remember(JobEvent.model_validate(run.summary))

    async def stop(self) -> None:
        """Stop every job, and wait until each has ended."""
        await asyncio.gather(*(slot.shutdown() for slot in self._slots.values()))


def _names(slots: list[JobSlot]) -> str:
    return ", ".join(slot.name for slot in slots)
