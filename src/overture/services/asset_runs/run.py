"""Assets runs: one pipeline for every asset of titles, seasons and collections.

An art run and a theme run each go through it with their own asset kinds and
sources. Each target gets exactly one decision line, starting with the
outcome it counts under:

* ``Queued`` - a download was created; it replaces what is in place, if anything.
* ``Adopted`` - a source's art is what is already in place, so it is saved as
  the selection and nothing is downloaded.
* ``Skipped`` - nothing to do under the run's options, or what is in place was
  kept, as no source ranked above Current selection replaced it.
* ``No match`` - no usable source had a candidate.
* ``Error`` - no decision could be made.

Downloads report a second line when they settle: ``Downloaded``, ``Skipped``
(cancelled) or ``Error``.
"""

lazy import dataclasses
lazy import logging
lazy from collections.abc import Awaitable, Callable
lazy from contextlib import aclosing
lazy from dataclasses import dataclass, field
lazy from functools import partial

lazy from overture.config import Settings
lazy from overture.db.ledger import Selection, local_file, missing_deliveries, selection
lazy from overture.db.models.media_collection import MediaCollection
lazy from overture.db.models.season import Season
lazy from overture.db.models.settings import get_app_settings
lazy from overture.db.session import Database
lazy from overture.db.stored import stored_id
lazy from overture.domain import (
    CURRENT_SELECTION_LABEL,
    CollectionPosterStyle,
    JobOutcome,
    ServerAsset,
)
lazy from overture.jobs.runner import JobContext, ManagedJob, run_managed_job
lazy from overture.jobs.tally import AssetsTally
lazy from overture.media_servers.registry import ProviderRegistry
lazy from overture.repositories.collections import CollectionRepository
lazy from overture.repositories.media_items import MediaItemRepository
lazy from overture.repositories.seasons import SeasonRepository
lazy from overture.schemas.asset_runs import ArtRunRequest, ThemeRunRequest
lazy from overture.services.art.collection_art import CollectionArtService
lazy from overture.services.art.matcher import ArtMatcher
lazy from overture.services.art.selection import adopt_art
lazy from overture.services.asset_runs.plan import (
    AssetPlan,
    Batch,
    RunParams,
    Target,
    checked_recently,
    holds,
    kept_reason,
    kinds,
    plan_run,
)
lazy from overture.services.asset_runs.sources import (
    Answer,
    BatchFacts,
    Decision,
    Notes,
    Sources,
)
lazy from overture.services.asset_runs.support import (
    DECIDE_CONCURRENCY,
    LEFT_LIBRARY,
    NOT_PUBLIC_ART_URL,
    CheckedStamper,
    queue_and_report,
    queue_download,
    refresh_folder_themes,
    refresh_scope,
    report_downloads,
)
lazy from overture.services.catalog.index import CatalogIndex
lazy from overture.services.downloads.collection_theme import (
    collection_themes_unavailable,
)
lazy from overture.services.downloads.queue import DownloadQueue
lazy from overture.services.downloads.watch import DownloadWatch
lazy from overture.services.downloads.youtube import YouTubeResolver
lazy from overture.services.items.library import emit_library_item_upserted
lazy from overture.services.local_assets.service import LocalAssets
lazy from overture.utils.art_urls import public_art_url
lazy from overture.utils.concurrency import in_order
lazy from overture.utils.failures import Failure, attempt
lazy from overture.utils.locks import KeyedLock
lazy from overture.utils.text import count_label

logger = logging.getLogger(__name__)

#: Why a run leaves a target that already holds the art or theme a source chose.
ALREADY_IN_PLACE = "the saved selection is already in place"


@dataclass(frozen=True, slots=True)
class _Keep:
    """A target settled as it is, no source having replaced what it holds."""

    outcome: JobOutcome
    reason: str
    #: What the sources asked to replace it said.
    notes: Notes = field(default_factory=Notes)


@dataclass(frozen=True, slots=True)
class _Restore:
    """A saved selection a required place no longer holds, and no source replaced."""

    saved: Selection
    reason: str
    #: What the sources asked to replace it said.
    notes: Notes = field(default_factory=Notes)


#: What deciding a target found: settled as it is, its saved selection to
#: restore, the sources' decision and notes, or the error that stopped it.
type _Outcome = _Keep | _Restore | Answer


@dataclass(frozen=True, slots=True)
class _Run:
    """Collaborators shared by every target of one run."""

    job: ManagedJob[AssetsTally]
    params: RunParams
    sources: Sources
    downloads: DownloadQueue
    watch: DownloadWatch
    asset_locks: KeyedLock[int | str]
    provider_registry: ProviderRegistry
    local_assets: LocalAssets
    stamper: CheckedStamper
    app_config: Settings
    database: Database
    #: Why no collection theme can be written, when none can.
    themes_unavailable: str | None

    @property
    def themes(self) -> bool:
        return isinstance(self.params, ThemeRunRequest)

    def queue(
        self,
        target: Target,
        value: str | None,
        *,
        upload_hash: str | None = None,
        poster_style: CollectionPosterStyle | None = None,
    ) -> Callable[[], Awaitable[bool]]:
        """Return how to queue the download that makes *value* the target's asset."""
        return lambda: queue_download(
            target.job(value, upload_hash=upload_hash, poster_style=poster_style),
            planned=selection(target.asset),
            downloads=self.downloads,
            asset_locks=self.asset_locks,
            on_queued=self.watch.tracking(target.label),
            database=self.database,
        )


def _count(count: int, *, collections: bool) -> str:
    return count_label(count, "collection asset" if collections else "asset")


async def _load(run: _Run, batch: Batch) -> tuple[list[Target], BatchFacts]:
    """Read one batch's files, then load its targets and what its sources read."""
    owner_ids = list(batch.visits)
    catalog = any(source.catalog for source in run.params.precedence.sources)
    if not batch.collections:
        await run.local_assets.reconcile(
            item_ids=owner_ids,
            kinds=kinds(run.params),
            source="assets.themes" if run.themes else "assets.art",
        )
    async with run.database.read_session() as session:
        targets: list[Target] = []
        if batch.collections:
            rows = await CollectionRepository(session).run_targets(
                collection_ids=owner_ids, include_unmonitored=True
            )
            index = (
                await CatalogIndex.build_collections(session, rows)
                if catalog
                else CatalogIndex.empty()
            )
            targets = [
                Target(row, kind)
                for row in rows
                for kind, _ in batch.visits.get(stored_id(row), ())
            ]
        else:
            # A refresh that completed a title may have unmonitored it; it
            # stays in the run that planned it.
            items = await MediaItemRepository(session).list_run_targets(
                item_ids=owner_ids, include_unmonitored=True
            )
            season_owners = [
                item_id
                for item_id, slots in batch.visits.items()
                if any(season_id is not None for _, season_id in slots)
            ]
            seasons: dict[int | None, Season] = {
                season.id: season
                for season in await SeasonRepository(session).list_tracked_for_items(
                    season_owners
                )
            }
            index = (
                await CatalogIndex.build(session, items)
                if catalog
                else CatalogIndex.empty()
            )
            for item in items:
                for kind, season_id in batch.visits.get(stored_id(item), ()):
                    if season_id is None:
                        targets.append(Target(item, kind))
                    elif season := seasons.get(season_id):
                        targets.append(Target(season, kind, item))
        settings = await get_app_settings(session)
    return targets, BatchFacts(
        index,
        settings.theme_search_format,
        (settings.min_duration_seconds, settings.max_duration_seconds),
    )


async def _decide(
    run: _Run, target: Target, *, facts: BatchFacts
) -> tuple[Target, _Outcome]:
    """Decide one target; nothing is reported, and only its files are recorded.

    A target holding a saved selection, or a theme in place, asks only the
    sources ranked above Current selection, and keeps what it holds when none
    of them decides; a saved selection missing from disk is downloaded again.
    Planning already skipped it if it was checked recently, unless it is a
    saved selection to restore, which then asks no source.
    """
    if (row := target.collection) is not None and target.kind is ServerAsset.THEME:
        if run.themes_unavailable:
            return target, _Keep(JobOutcome.SKIPPED, run.themes_unavailable)
        target = dataclasses.replace(
            target,
            owner=await refresh_folder_themes(
                row,
                asset_locks=run.asset_locks,
                provider_registry=run.provider_registry,
                publisher=run.job.context.publisher,
                database=run.database,
            ),
        )
    holding = holds(target.asset)
    sources = run.params.precedence.asked(holding=holding)
    if holding and (not sources or checked_recently(target.last_checked, run.params)):
        return target, _kept(target, None)
    answer = await run.sources.ask(target, facts, sources)
    if answer.decision is not None or not holding:
        return target, answer
    return target, _kept(target, answer.notes)


async def _decide_or_fail(
    run: _Run, target: Target, *, facts: BatchFacts
) -> tuple[Target, _Outcome | Failure]:
    """Decide one target, returning what failed it instead of ending the run."""
    decided = await attempt(
        f"Deciding {target.label}", _decide(run, target, facts=facts)
    )
    return (target, decided) if isinstance(decided, Failure) else decided


def _kept(target: Target, notes: Notes | None) -> _Keep | _Restore:
    """Keep what a target holds: its saved selection, restored if missing, or theme.

    *notes* are what the sources asked to replace it said, ``None`` when none
    was asked.
    """
    asset = target.asset
    saved = selection(asset)
    said = None if notes is None else "; ".join([*notes.declined, *notes.empty])
    notes = notes or Notes()
    if saved is not None and missing_deliveries(asset):
        if asset.generated_style is not None:
            # Sent as an upload it would stop being drawn again; the
            # collection's sync draws it and sends it to the copies lacking it.
            return _Keep(
                JobOutcome.SKIPPED,
                "keeps its generated art, which its next sync sends",
                notes,
            )
        reason = _restore_reason(target) + (f"; {said}" if said else "")
        return _Restore(saved, reason, notes)
    return _Keep(
        JobOutcome.SKIPPED, kept_reason(saved=saved is not None, said=said), notes
    )


async def _stamp(run: _Run, target: Target) -> None:
    """Record that the target's owner was checked, for the skip-recent window."""
    owner, title = target.owner, target.title
    stamped = await attempt(
        f"Recording the check of {target.label}",
        run.stamper.add(collection_id=owner.id)
        if isinstance(owner, MediaCollection)
        else run.stamper.add(
            item_id=title.id if title else None,
            season_id=owner.id if isinstance(owner, Season) else None,
        ),
    )
    if isinstance(stamped, Failure):
        await run.job.report(
            JobOutcome.ERROR,
            target.label,
            f"could not record the check time: {stamped.reason}",
            finished=False,
        )


def _restore_reason(target: Target) -> str:
    if target.collection is not None:
        return "restores the saved selection"
    missing = (
        "missing" if local_file(target.asset) is None else "replaced outside Overture"
    )
    return f"restores the saved selection; local file {missing}"


_CHANGED_MEANWHILE = (
    "the art in place or its selection changed while it was being compared; "
    "it is checked again on the next run"
)


async def _adopt(run: _Run, target: Target, decision: Decision) -> None:
    """Save a source's art as the selection of what is in place, and report it."""
    job = run.job
    art_type = target.kind.art_type
    if art_type is None:
        raise ValueError("Only artwork is adopted")
    url = await public_art_url(decision.value, app_config=run.app_config)
    if url is None:
        await job.report(JobOutcome.SKIPPED, target.label, NOT_PUBLIC_ART_URL)
        return
    if (row := target.collection) is not None:
        if run.sources.art is None:
            raise ValueError("Collection art runs adopt through collection art")
        if not await run.sources.art.adopt(
            stored_id(row),
            art_type,
            url,
            decision.poster_style,
            planned=selection(target.asset),
        ):
            await job.report(JobOutcome.SKIPPED, target.label, _CHANGED_MEANWHILE)
            return
        sent = "nothing uploaded"
    else:
        title = target.title
        if title is None or decision.verified is None:
            raise ValueError("A title's art is adopted for a verified local file")
        if not await adopt_art(
            stored_id(title),
            art_type,
            season_id=target.owner.id if isinstance(target.owner, Season) else None,
            url=url,
            verified=decision.verified,
            planned=selection(target.asset),
            asset_storage=run.local_assets.asset_storage,
            database=run.database,
        ):
            await job.report(JobOutcome.SKIPPED, target.label, _CHANGED_MEANWHILE)
            return
        await emit_library_item_upserted(
            stored_id(title), "assets.art", job.context.publisher, database=run.database
        )
        sent = "nothing downloaded"
    await job.report(
        JobOutcome.ADOPTED, target.label, f"{decision.reason}; selection saved, {sent}"
    )
    await _stamp(run, target)


async def _source_errors(run: _Run, target: Target, notes: Notes) -> None:
    """Report each source that failed before the target was decided, on its own line."""
    for error in notes.errors:
        await run.job.report(JobOutcome.ERROR, target.label, error, finished=False)


async def _act(run: _Run, target: Target, decision: Decision, notes: Notes) -> None:
    """Adopt or queue what a source decided, and report it."""
    job = run.job
    await _source_errors(run, target, notes)
    asset = target.asset
    saved = selection(asset)
    if (
        saved is not None
        and (saved.url or saved.youtube_id) == decision.value
        and not missing_deliveries(asset)
    ):
        await job.report(JobOutcome.SKIPPED, target.label, ALREADY_IN_PLACE)
        await _stamp(run, target)
        return
    if decision.adopt:
        await _adopt(run, target, decision)
        return
    if await queue_and_report(
        job,
        target.label,
        decision.reason,
        run.queue(target, decision.value, poster_style=decision.poster_style),
    ):
        await _stamp(run, target)


async def _undecided(run: _Run, target: Target, notes: Notes) -> None:
    """Report a target no source decided, keeping what is in place.

    A source that failed may have decided, so the target is left unchecked
    for the next run to ask it again.
    """
    if notes.errors:
        await run.job.report(JobOutcome.ERROR, target.label, notes.text())
        return
    if notes.declined:
        await run.job.report(
            JobOutcome.SKIPPED,
            target.label,
            f"kept the local file: {notes.text()} (ranking OvertureDB above "
            f"{CURRENT_SELECTION_LABEL} would replace it)",
        )
    else:
        await run.job.report(JobOutcome.NO_MATCH, target.label, notes.text())
    await _stamp(run, target)


async def _run_batch(run: _Run, batch: Batch) -> None:
    """Load one batch, then decide and visit its targets in plan order."""
    targets, facts = await _load(run, batch)
    planned = sum(len(slots) for slots in batch.visits.values())
    if missing := planned - len(targets):
        await run.job.report(
            JobOutcome.SKIPPED,
            _count(missing, collections=batch.collections),
            LEFT_LIBRARY,
            count=missing,
        )
    # Sources are asked for a few targets at once; each is still reported and
    # acted on in plan order.
    async with aclosing(
        in_order(
            targets,
            partial(_decide_or_fail, run, facts=facts),
            limit=DECIDE_CONCURRENCY,
        )
    ) as decided:
        async for target, outcome in decided:
            if run.job.stop_requested():
                return
            await _visit(run, target, outcome)


async def _visit(run: _Run, target: Target, outcome: _Outcome | Failure) -> None:
    """Report and act on one decided target, never failing the batch."""
    visited = (
        outcome
        if isinstance(outcome, Failure)
        else await attempt(f"Visiting {target.label}", _settle(run, target, outcome))
    )
    if isinstance(visited, Failure):
        await run.job.report(JobOutcome.ERROR, target.label, visited.reason)


async def _settle(run: _Run, target: Target, outcome: _Outcome) -> None:
    """Report a decided target, and do what was decided."""
    job = run.job
    if isinstance(outcome, _Keep | _Restore):
        await _source_errors(run, target, outcome.notes)
    if isinstance(outcome, _Keep):
        await job.report(outcome.outcome, target.label, outcome.reason)
    elif isinstance(outcome, _Restore):
        saved = outcome.saved
        await queue_and_report(
            job,
            target.label,
            outcome.reason,
            run.queue(
                target,
                saved.url or saved.youtube_id,
                upload_hash=saved.upload_hash,
                poster_style=target.asset.poster_style,
            ),
        )
    elif outcome.decision is None:
        await _undecided(run, target, outcome.notes)
    else:
        await _act(run, target, outcome.decision, outcome.notes)


async def _visit_plan(run: _Run, plan: AssetPlan) -> None:
    """Visit the plan's batches in order, reporting downloads as they finish."""
    async with report_downloads(run.job, run.watch, downloads=run.downloads):
        try:
            for batch in plan.batches():
                if run.job.stop_requested():
                    return
                await _run_batch(run, batch)
        finally:
            await run.stamper.flush()


async def _run(
    context: JobContext,
    params: RunParams,
    sources: Sources,
    *,
    downloads: DownloadQueue,
    asset_locks: KeyedLock[int | str],
    provider_registry: ProviderRegistry,
    local_assets: LocalAssets,
    app_config: Settings,
    database: Database,
) -> None:
    """Plan the whole run, then visit its targets a batch at a time.

    The total is fixed before the first target is visited; only planned
    visits have their files read and their sources asked.
    """
    themes = isinstance(params, ThemeRunRequest)
    with downloads.watch() as watch:
        async with run_managed_job(context, AssetsTally(), database=database) as job:
            run = _Run(
                job=job,
                params=params,
                sources=sources,
                downloads=downloads,
                watch=watch,
                asset_locks=asset_locks,
                provider_registry=provider_registry,
                local_assets=local_assets,
                stamper=CheckedStamper(database=database),
                app_config=app_config,
                database=database,
                themes_unavailable=collection_themes_unavailable(
                    provider_registry.collection_providers()
                )
                if themes
                else None,
            )
            await job.started()
            await refresh_scope(
                params,
                local_assets=local_assets,
                asset_locks=asset_locks,
                provider_registry=provider_registry,
                publisher=context.publisher,
                database=database,
            )
            plan = await plan_run(params, database=database, read=job.read)
            await job.planned(plan.total)
            for (collections, outcome, reason), count in plan.decided.items():
                await job.report(
                    outcome, _count(count, collections=collections), reason, count=count
                )
            await _visit_plan(run, plan)


async def run_art(
    context: JobContext,
    params: ArtRunRequest,
    *,
    downloads: DownloadQueue,
    asset_locks: KeyedLock[int | str],
    provider_registry: ProviderRegistry,
    art_matcher: ArtMatcher,
    art: CollectionArtService,
    local_assets: LocalAssets,
    app_config: Settings,
    database: Database,
) -> None:
    """Run an Assets art job: posters, backgrounds and season posters."""
    await _run(
        context,
        params,
        Sources(params, art_matcher=art_matcher, art=art),
        downloads=downloads,
        asset_locks=asset_locks,
        provider_registry=provider_registry,
        local_assets=local_assets,
        app_config=app_config,
        database=database,
    )


async def run_themes(
    context: JobContext,
    params: ThemeRunRequest,
    *,
    downloads: DownloadQueue,
    asset_locks: KeyedLock[int | str],
    provider_registry: ProviderRegistry,
    youtube_resolver: YouTubeResolver,
    local_assets: LocalAssets,
    app_config: Settings,
    database: Database,
) -> None:
    """Run an Assets theme job, for titles and collections."""
    await _run(
        context,
        params,
        Sources(params, youtube_resolver=youtube_resolver),
        downloads=downloads,
        asset_locks=asset_locks,
        provider_registry=provider_registry,
        local_assets=local_assets,
        app_config=app_config,
        database=database,
    )
