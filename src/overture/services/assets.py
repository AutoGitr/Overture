"""Assets runs - art and theme jobs started together, by hand or on a schedule."""

lazy import asyncio
lazy from functools import partial

lazy from overture.db.models.saved_schedule import SavedSchedule
lazy from overture.domain import JobKind, JobOutcome
lazy from overture.jobs.registry import Jobs, WaitReporter
lazy from overture.jobs.runner import JobBody
lazy from overture.schemas.asset_runs import (
    AssetsRequest,
    AssetsRunResponse,
)
lazy from overture.schemas.jobs import JobEvent
lazy from overture.services.asset_runs.run import AssetRuns
lazy from overture.services.schedules.runs import ScheduleRunResult, job_run_summary

#: The counters of an Assets run's jobs, as its schedule shows them.
_ASSETS_COUNTERS = frozendict(
    {
        JobOutcome.QUEUED: "queued",
        JobOutcome.ADOPTED: "adopted",
        JobOutcome.SKIPPED: "skipped",
        JobOutcome.NO_MATCH: "unmatched",
        JobOutcome.ERROR: "failed",
    }
)


class AssetsService:
    """Starts Assets runs, by hand or as a schedule says."""

    def __init__(self, *, jobs: Jobs, runs: AssetRuns) -> None:
        self._jobs = jobs
        self._runs = runs

    def start_run(self, params: AssetsRequest) -> AssetsRunResponse:
        """Start the selected jobs now, each unless its slot is busy."""
        response = AssetsRunResponse()
        for kind, body in self._selected_runs(params).items():
            started = self._jobs.start(kind, body)
            status = "started" if started else "already_running"
            if kind is JobKind.ASSETS_ART:
                response.art = status
            else:
                response.themes = status
        return response

    async def run_schedule(
        self, saved: SavedSchedule, report: WaitReporter, name: str | None
    ) -> ScheduleRunResult:
        """Start the selected jobs once their slots are free, then await them.

        A scheduled run waits for a running full sync and for whatever is
        already in each slot, rather than polling either on a timer.
        """
        config = AssetsRequest.model_validate(saved.payload)
        waits: dict[JobKind, str] = {}

        async def run(kind: JobKind, body: JobBody) -> JobEvent | None:
            def note(waiting_for: str | None) -> None:
                if waiting_for is None:
                    waits.pop(kind, None)
                else:
                    waits[kind] = waiting_for
                report(", ".join(dict.fromkeys(waits.values())) or None)

            return await self._jobs.run(kind, body, schedule=name, report=note)

        ended = await asyncio.gather(
            *(run(kind, body) for kind, body in self._selected_runs(config).items())
        )
        return ScheduleRunResult(job_run_summary(ended, _ASSETS_COUNTERS))

    def _selected_runs(self, config: AssetsRequest) -> dict[JobKind, JobBody]:
        """Return the body of each job *config* selects."""
        runs: dict[JobKind, JobBody] = {}
        if (art := config.art_request()) is not None:
            runs[JobKind.ASSETS_ART] = partial(self._runs.run, params=art)
        if (themes := config.theme_request()) is not None:
            runs[JobKind.ASSETS_THEMES] = partial(self._runs.run, params=themes)
        return runs
