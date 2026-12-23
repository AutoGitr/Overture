"""What a managed job counts and collects while it runs."""

lazy from dataclasses import dataclass, field, fields
lazy from typing import override

lazy from overture.schemas.base import StrictBaseModel


@dataclass(slots=True)
class JobTally:
    """Progress and collected results for one managed job run.

    ``total`` is ``None`` while the run plans its work, counting what it
    reads in ``read``, and is set once, by :meth:`ManagedJob.planned`, from
    the complete work list. It never changes after that, so ``done`` only
    ever climbs towards a fixed number. Counts of outcomes are not kept here:
    the run's log entries are the only source of them
    (:class:`~overture.jobs.progress_log.OutcomeCounts`).
    """

    done: int = 0
    total: int | None = None
    #: Targets read while the run plans, which shows it working until the
    #: total is known.
    read: int = 0

    _persisted_count: int = field(default=0, init=False, repr=False)
    _collected: list[StrictBaseModel] = field(
        default_factory=list[StrictBaseModel], init=False, repr=False
    )

    @property
    def result_count(self) -> int:
        """How many results the run has collected, written or not."""
        return self._persisted_count + len(self._collected)

    def drain_results(self) -> list[StrictBaseModel]:
        """Return the results not yet written, and count them as written."""
        batch = self._collected
        self._persisted_count += len(batch)
        self._collected = []
        return batch

    def restore_results(self, batch: list[StrictBaseModel]) -> None:
        """Take back *batch*, which a failed write did not keep."""
        self._collected = batch + self._collected
        self._persisted_count -= len(batch)

    def collect(self, *items: StrictBaseModel) -> None:
        """Add results, which the run's next event carries."""
        self._collected.extend(items)

    def counters(self) -> dict[str, int | None]:
        """Return this tally's counters, in declaration order."""
        return {
            f.name: getattr(self, f.name)
            for f in fields(self)
            if not f.name.startswith("_")
        }


@dataclass(slots=True)
class AssetsTally(JobTally):
    """Assets runs, whose queued downloads settle after matching is over.

    ``settled`` counts the downloads that have since ended, whether
    downloaded or failed.
    """

    settled: int = 0


@dataclass(slots=True)
class FindingsTally(JobTally):
    """An asset scan or audit, which streams the findings it collects."""

    @override
    def counters(self) -> dict[str, int | None]:
        """Return the counters with how many findings the run has collected."""
        return {**super().counters(), "results_total": self.result_count}
