"""Assets runs - art and theme jobs started together - and their schedules."""

lazy import asyncio
lazy from collections.abc import Callable, Coroutine
lazy from dataclasses import dataclass
lazy from typing import Any

lazy from overture.config import Settings
lazy from overture.db.session import Database
lazy from overture.domain import JobOutcome, ScheduleKind
lazy from overture.jobs.gate import WaitReporter
lazy from overture.jobs.registry import BackgroundJobRegistry
lazy from overture.jobs.runner import JobContext
lazy from overture.jobs.slot import JobSnapshot, ManagedBackgroundJob
lazy from overture.media_servers.registry import ProviderRegistry
lazy from overture.schemas.asset_runs import (
    ArtRunRequest,
    AssetsRequest,
    AssetsRunResponse,
    AssetsScheduleResponse,
    AssetsStopRequest,
    ThemeRunRequest,
)
lazy from overture.schemas.common import Status, StatusResponse
lazy from overture.services.art.candidates import ArtCandidates
lazy from overture.services.art.collection_art import CollectionArtService
lazy from overture.services.art.matcher import ArtMatcher
lazy from overture.services.asset_runs.run import run_art, run_themes
lazy from overture.services.downloads.queue import DownloadQueue
lazy from overture.services.downloads.youtube import YouTubeResolver
lazy from overture.services.local_assets.service import LocalAssets
lazy from overture.services.schedules.named import (
    Attribution,
    NamedSchedule,
    NamedSchedules,
    ScheduleRunResult,
    job_run_summary,
)
lazy from overture.services.schedules.scheduler import SchedulerService
lazy from overture.utils.locks import KeyedLock
lazy from overture.ws.events import EventPublisher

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


@dataclass(slots=True, frozen=True)
class _AssetsJobRun:
    """One selected internal job for a unified assets run."""

    job: ManagedBackgroundJob
    factory: Callable[[JobContext], Coroutine[Any, Any, None]]


class AssetsService:
    """Owns unified assets runs and the saved assets schedules."""

    def __init__(
        self,
        *,
        background_jobs: BackgroundJobRegistry,
        downloads: DownloadQueue,
        asset_locks: KeyedLock[int | str],
        provider_registry: ProviderRegistry,
        art_matcher: ArtMatcher,
        art: CollectionArtService,
        candidates: ArtCandidates,
        youtube_resolver: YouTubeResolver,
        scheduler: SchedulerService,
        publisher: EventPublisher,
        app_config: Settings,
        local_assets: LocalAssets,
        database: Database,
    ) -> None:
        self._app_config = app_config
        self._database = database
        self.background_jobs = background_jobs
        self.downloads = downloads
        self._asset_locks = asset_locks
        self._provider_registry = provider_registry
        self.art_matcher = art_matcher
        self._art = art
        self._candidates = candidates
        self.local_assets = local_assets
        self.youtube_resolver = youtube_resolver
        self.schedules = NamedSchedules(
            ScheduleKind.ASSETS,
            config_model=AssetsRequest,
            response_model=AssetsScheduleResponse,
            run=self._run_schedule,
            scheduler=scheduler,
            publisher=publisher,
            app_config=app_config,
            database=database,
        )

    @property
    def healthy(self) -> bool:
        """Whether saved schedules are still being processed."""
        return self.schedules.healthy

    async def start(self) -> None:
        """Register saved schedules and start running them."""
        await self.schedules.start()

    async def stop(self) -> None:
        """Stop running saved schedules."""
        await self.schedules.stop()

    def start_run(self, params: AssetsRequest) -> AssetsRunResponse:
        """Start the selected jobs now, each unless its slot is busy."""
        response = AssetsRunResponse()
        for run in self._selected_runs(params):
            status = (
                "started"
                if self.background_jobs.library_gate.start(
                    "assets", run.job, run.factory
                )
                else "already_running"
            )
            if run.job is self.background_jobs.art_match:
                response.art = status
            else:
                response.themes = status
        return response

    def stop_run(self, params: AssetsStopRequest) -> StatusResponse:
        """Stop selected Assets runs; each run cancels only its own downloads."""
        jobs = [
            job
            for job, selected in (
                (self.background_jobs.art_match, params.art),
                (self.background_jobs.theme_match, params.themes),
            )
            if selected
        ]
        if not jobs:
            return StatusResponse(status=Status.NO_JOBS_SELECTED)

        stopping = [job.request_stop() for job in jobs]
        return StatusResponse(status=Status.STOPPING if any(stopping) else Status.IDLE)

    async def _run_schedule(
        self,
        schedule: NamedSchedule[AssetsRequest],
        report: WaitReporter,
        attribution: Attribution,
    ) -> ScheduleRunResult:
        """Start the selected jobs once their slots are free, then await them.

        A scheduled run waits for a running full sync and for whatever is
        already in each slot, rather than polling either on a timer.
        """
        runs = self._selected_runs(schedule.config)
        waits: dict[str, str] = {}

        def reporter(job_name: str) -> WaitReporter:
            def note(waiting_for: str | None) -> None:
                if waiting_for is None:
                    waits.pop(job_name, None)
                else:
                    waits[job_name] = waiting_for
                report(", ".join(dict.fromkeys(waits.values())) or None)

            return note

        async def run_one(run: _AssetsJobRun) -> JobSnapshot | None:
            await self.background_jobs.library_gate.run(
                "assets",
                run.job,
                attribution(run.factory),
                report=reporter(run.job.name),
            )
            return run.job.final_snapshot

        snapshots = await asyncio.gather(*(run_one(run) for run in runs))
        summary = job_run_summary(snapshots, _ASSETS_COUNTERS)
        for run, snapshot in zip(runs, snapshots, strict=True):
            await run.job.retire_result(snapshot)
        return ScheduleRunResult(summary)

    def _selected_runs(self, config: AssetsRequest) -> list[_AssetsJobRun]:
        runs: list[_AssetsJobRun] = []
        art_params = config.art_request()
        theme_params = config.theme_request()
        if art_params is not None:
            runs.append(
                _AssetsJobRun(
                    job=self.background_jobs.art_match,
                    factory=lambda context, params=art_params: self._run_art_worker(
                        context, params
                    ),
                )
            )
        if theme_params is not None:
            runs.append(
                _AssetsJobRun(
                    job=self.background_jobs.theme_match,
                    factory=lambda context, params=theme_params: self._run_theme_worker(
                        context, params
                    ),
                )
            )
        return runs

    async def _run_art_worker(
        self,
        context: JobContext,
        params: ArtRunRequest,
    ) -> None:
        await run_art(
            context,
            params,
            downloads=self.downloads,
            asset_locks=self._asset_locks,
            provider_registry=self._provider_registry,
            art_matcher=self.art_matcher,
            art=self._art,
            candidates=self._candidates,
            local_assets=self.local_assets,
            app_config=self._app_config,
            database=self._database,
        )

    async def _run_theme_worker(
        self,
        context: JobContext,
        params: ThemeRunRequest,
    ) -> None:
        await run_themes(
            context,
            params,
            downloads=self.downloads,
            asset_locks=self._asset_locks,
            provider_registry=self._provider_registry,
            youtube_resolver=self.youtube_resolver,
            app_config=self._app_config,
            local_assets=self.local_assets,
            database=self._database,
        )
