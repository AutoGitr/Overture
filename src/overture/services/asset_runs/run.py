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

lazy from collections import defaultdict
lazy from collections.abc import Awaitable, Callable
lazy from contextlib import aclosing
lazy from dataclasses import dataclass, field, replace

lazy from overture.config import Settings
lazy from overture.db.ledger import (
    Destination,
    FileFacts,
    delivery,
    file_facts,
    local_file,
    missing_deliveries,
    read_asset,
    record_file,
    selection,
)
lazy from overture.db.models.media_collection import MediaCollection
lazy from overture.db.models.season import Season
lazy from overture.db.models.settings import get_app_settings
lazy from overture.db.session import CHUNK_SIZE, Database
lazy from overture.db.stored import stored_id
lazy from overture.domain import (
    CURRENT_SELECTION_LABEL,
    DeliveryChannel,
    JobOutcome,
    ServerAsset,
)
lazy from overture.jobs.runner import ManagedJob
lazy from overture.media_servers.registry import ProviderRegistry
lazy from overture.repositories.collections import CollectionRepository
lazy from overture.repositories.media_items import MediaItemRepository
lazy from overture.schemas.asset_runs import ThemeRunRequest
lazy from overture.services.art.candidates import ArtCandidates, CandidatePolicy
lazy from overture.services.art.collection_art import CollectionArtService
lazy from overture.services.art.matcher import ArtMatcher
lazy from overture.services.asset_runs.plan import (
    Batch,
    RunParams,
    checked_recently,
    collections_in_scope,
    holds,
    kept_reason,
    kinds,
    plan_run,
    read_collections,
    read_titles,
    slot,
)
lazy from overture.services.asset_runs.sources import (
    Answer,
    ArtSources,
    BatchFacts,
    Decision,
    Notes,
    Sources,
    ThemeSources,
)
lazy from overture.services.asset_runs.support import (
    queue_download,
    record_checks,
    report_downloads,
)
lazy from overture.services.collection_policy.locks import collection_lock
lazy from overture.services.collection_policy.themes import (
    collection_themes_unavailable,
    theme_folders,
)
lazy from overture.services.downloads.queue import Download, DownloadQueue, JobTarget
lazy from overture.services.downloads.targets import Target
lazy from overture.services.downloads.youtube import YouTubeResolver
lazy from overture.services.items.library import emit_library_item_upserted
lazy from overture.services.local_assets.service import LocalAssets
lazy from overture.services.storage.collection_folders import inspect_theme_file
lazy from overture.utils.art_urls import PublicArtUrl, public_art_url
lazy from overture.utils.concurrency import in_order
lazy from overture.utils.errors import NotFoundError
lazy from overture.utils.failures import Failure, attempt
lazy from overture.utils.locks import KeyedLock
lazy from overture.utils.present import present
lazy from overture.utils.text import count_label
lazy from overture.utils.threads import finish, owned_thread
lazy from overture.ws.events import EventPublisher

#: Targets whose sources are asked at once. Asking mostly waits on image
#: downloads or a yt-dlp search, so a few overlap without flooding providers.
_DECIDE_CONCURRENCY = 4

#: Why a run leaves a target that already holds the art or theme a source chose.
ALREADY_IN_PLACE = "the saved selection is already in place"
#: Why planned targets could not be visited: their row left the library.
LEFT_LIBRARY = "no longer in the library"
_CHANGED_MEANWHILE = (
    "the art in place or its selection changed while it was being compared; "
    "it is checked again on the next run"
)


def _count(count: int, *, collections: bool) -> str:
    return count_label(count, "collection asset" if collections else "asset")


@dataclass(frozen=True, slots=True, kw_only=True)
class AssetRuns:
    """Run Assets jobs, for artwork or for themes, with what every run works with."""

    downloads: DownloadQueue
    asset_locks: KeyedLock[int | str]
    provider_registry: ProviderRegistry
    local_assets: LocalAssets
    art_matcher: ArtMatcher
    collection_art: CollectionArtService
    candidates: ArtCandidates
    youtube_resolver: YouTubeResolver
    app_config: Settings
    database: Database

    async def run(self, job: ManagedJob, params: RunParams) -> None:
        """Plan the whole run, then visit its targets a batch at a time.

        The total is fixed before the first target is visited; only planned
        visits have their files read and their sources asked.
        """
        unavailable = None
        if isinstance(params, ThemeRunRequest):
            sources = ThemeSources(self.youtube_resolver)
            unavailable = collection_themes_unavailable(
                self.provider_registry.providers()
            )
        else:
            sources = ArtSources(
                params,
                matcher=self.art_matcher,
                collection_art=self.collection_art,
                candidates=self.candidates,
                asset_storage=self.local_assets.asset_storage,
                database=self.database,
            )
        await self.refresh(params, job.publisher)
        plan = await plan_run(
            params,
            database=self.database,
            read=job.read,
            themes_unavailable=unavailable,
        )
        await job.planned(plan.total)
        for (collections, outcome, reason), count in plan.decided.items():
            await job.report(
                outcome, _count(count, collections=collections), reason, count=count
            )
        await sources.prepare(plan.visited)
        async with report_downloads(job, self.downloads) as follow:
            run = _Run(self, job, params, sources, follow)
            for batch in plan.batches():
                await run.visit(batch)

    async def refresh(self, params: RunParams, publisher: EventPublisher) -> None:
        """Record the files of what the run's slots hold as they are, before planning.

        Planning keeps what a slot holds on the strength of its recorded file: a
        saved selection, or a theme in place. A file deleted or replaced since the
        last refresh has to be seen first. Only titles and collection theme
        folders with such a file of the run's kinds are refreshed, for those kinds
        alone, and an unchanged file costs one stat without being read. Every other
        target is visited, or decided without its files, and a visit refreshes the
        files it decides on.
        """
        if isinstance(params, ThemeRunRequest) and params.collection_scope:
            await self._refresh_theme_folders(params, publisher)
        if params.collection_scope and not params.library_ids:
            return
        wanted = kinds(params)
        after_id = 0
        while True:
            async with self.database.read_session() as session:
                item_ids = await MediaItemRepository(
                    session
                ).run_target_ids_keeping_files(
                    params.library_ids,
                    kinds=wanted,
                    item_ids=params.item_ids,
                    include_unmonitored=params.include_unmonitored,
                    after_id=after_id,
                    limit=CHUNK_SIZE,
                )
            if item_ids:
                await self.local_assets.reconcile(item_ids=item_ids, kinds=wanted)
            if len(item_ids) < CHUNK_SIZE:
                return
            after_id = item_ids[-1]

    async def _refresh_theme_folders(
        self, params: ThemeRunRequest, publisher: EventPublisher
    ) -> None:
        """Refresh the recorded Jellyfin theme files of the collections in scope."""
        if not any(
            provider.collections.themes is DeliveryChannel.FILE
            and provider.server.collections_path is not None
            for provider in self.provider_registry.providers()
        ):
            return
        async for rows in collections_in_scope(params, database=self.database):
            for row in rows:
                if holds(read_asset(row, ServerAsset.THEME)):
                    # A failure is met again, and reported, when the target is
                    # visited.
                    await attempt(
                        f"Refreshing the theme files of collection {row.id}",
                        self.refresh_theme_folder(row, publisher),
                    )

    async def refresh_theme_folder(
        self, row: MediaCollection, publisher: EventPublisher
    ) -> MediaCollection:
        """Record the theme file each Jellyfin server's folder holds for *row*."""
        async with self.asset_locks.acquire(collection_lock(row.id)):
            async with self.database.read_session() as session:
                current = await CollectionRepository(session).get(stored_id(row))
            if current is None:
                raise NotFoundError("Collection no longer exists")
            theme = read_asset(current, ServerAsset.THEME)
            changed: list[tuple[Destination, FileFacts | None]] = []
            for folder in await theme_folders(current, self.provider_registry):
                recorded = file_facts(delivery(theme, folder.destination))
                facts = await owned_thread(inspect_theme_file, folder.path, recorded)
                if facts != recorded:
                    changed.append((folder.destination, facts))
            if not changed:
                return current
            async with self.database.write_session() as session:
                current = await session.get_one(MediaCollection, stored_id(row))
                for destination, facts in changed:
                    record_file(
                        current, ServerAsset.THEME, facts, destination=destination
                    )
                session.add(current)
        publisher.publish(
            "collection.updated", {"collection_id": current.id, "titles": False}
        )
        return current


@dataclass(frozen=True, slots=True)
class _Run:
    """One run's visits to the targets its plan did not decide."""

    services: AssetRuns
    job: ManagedJob
    params: RunParams
    sources: Sources
    #: Reports how a download the run queued ends.
    follow: Callable[[Download, str], None]
    #: The targets the batch under way finished with, for the skip-recent window.
    checked: list[Target] = field(default_factory=list[Target])

    async def visit(self, batch: Batch) -> None:
        """Load one batch, then decide and settle its targets in plan order."""
        targets, facts = await self._load(batch)
        planned = sum(len(slots) for slots in batch.visits.values())
        if missing := planned - len(targets):
            await self.job.report(
                JobOutcome.SKIPPED,
                _count(missing, collections=batch.collections),
                LEFT_LIBRARY,
                count=missing,
            )

        async def decide(target: Target) -> tuple[Target, Answer | Failure | None]:
            decided = await attempt(
                f"Deciding {target.label}", self._decide(target, facts)
            )
            return (target, decided) if isinstance(decided, Failure) else decided

        try:
            # Sources are asked for a few targets at once; each is still reported
            # and acted on in plan order.
            async with aclosing(
                in_order(targets, decide, limit=_DECIDE_CONCURRENCY)
            ) as decisions:
                async for target, decided in decisions:
                    settled = (
                        decided
                        if isinstance(decided, Failure)
                        else await attempt(
                            f"Visiting {target.label}", self._settle(target, decided)
                        )
                    )
                    if isinstance(settled, Failure):
                        await self.job.report(
                            JobOutcome.ERROR, target.label, settled.reason
                        )
        finally:
            await self._record_checks()

    async def _record_checks(self) -> None:
        """Stamp what the batch checked; what fails to is asked again next run."""
        checked = self.checked.copy()
        self.checked.clear()
        if not checked:
            return
        recorded = await attempt(
            "Recording checked assets",
            record_checks(checked, database=self.services.database),
        )
        if isinstance(recorded, Failure):
            await self.job.report(
                JobOutcome.ERROR,
                count_label(len(checked), "asset"),
                f"could not record the check time: {recorded.reason}",
                finished=False,
            )

    async def _load(self, batch: Batch) -> tuple[list[Target], BatchFacts]:
        """Read one batch's files, then load its targets and what its sources read."""
        owner_ids = list(batch.visits)
        if not batch.collections:
            await self.services.local_assets.reconcile(
                item_ids=owner_ids, kinds=kinds(self.params)
            )
        async with self.services.database.read_session() as session:
            if batch.collections:
                rows = await CollectionRepository(session).run_targets(
                    collection_ids=owner_ids, include_unmonitored=True
                )
                targets, index = await read_collections(session, rows, self.params)
            else:
                # A refresh that completed a title may have unmonitored it; it
                # stays in the run that planned it.
                items = await MediaItemRepository(session).list_run_targets(
                    item_ids=owner_ids, include_unmonitored=True
                )
                targets, index = await read_titles(
                    session,
                    items,
                    self.params,
                    catalog=any(
                        source.catalog for source in self.params.precedence.sources
                    ),
                )
            settings = await get_app_settings(session)
        seasons: defaultdict[int, list[Season]] = defaultdict(list)
        for target in targets:
            if isinstance(target.owner, Season):
                seasons[target.owner.media_item_id].append(target.owner)
        return [
            target
            for target in targets
            if slot(target)
            in batch.visits[stored_id(target.collection or target.title)]
        ], BatchFacts(
            index,
            CandidatePolicy.of(settings),
            settings.theme_search_format,
            (settings.min_duration_seconds, settings.max_duration_seconds),
            seasons,
        )

    async def _decide(
        self, target: Target, facts: BatchFacts
    ) -> tuple[Target, Answer | None]:
        """Ask a target's sources; nothing is reported, and only its files recorded.

        A target holding a saved selection, or a theme in place, asks only the
        sources ranked above Current selection, and keeps what it holds when none
        of them decides. Planning already skipped it if it was checked recently,
        unless it is a saved selection to restore, which then asks no source.

        Returns:
            The target, with its files as they are now, and what its sources
            said: ``None`` when it keeps what it holds without asking any.
        """
        if (row := target.collection) is not None and target.kind is ServerAsset.THEME:
            row = await self.services.refresh_theme_folder(row, self.job.publisher)
            target = replace(target, owner=row)
        holding = holds(target.asset)
        sources = self.params.precedence.asked(holding=holding)
        if holding and (
            not sources or checked_recently(target.last_checked, self.params)
        ):
            return target, None
        return target, await self.sources.ask(target, facts, sources)

    async def _settle(self, target: Target, answer: Answer | None) -> None:
        """Do what was decided for a target, and report it."""
        if answer is None:
            await self._keep(target, None)
        elif answer.decision is None and not holds(target.asset):
            await self._undecided(target, answer.notes)
        else:
            # A source that failed before the target was decided has its own line.
            for error in answer.notes.errors:
                await self.job.report(
                    JobOutcome.ERROR, target.label, error, finished=False
                )
            if answer.decision is None:
                await self._keep(target, answer.notes)
            else:
                await self._act(target, answer.decision)

    async def _keep(self, target: Target, notes: Notes | None) -> None:
        """Keep what a target holds: its theme, or its selection, restored if missing.

        *notes* are what the sources asked to replace it said, ``None`` when none
        was asked.
        """
        asset = target.asset
        saved = selection(asset)
        said = None if notes is None else "; ".join([*notes.declined, *notes.empty])
        if saved is None or not missing_deliveries(asset):
            reason = kept_reason(saved=saved is not None, said=said)
        elif asset.generated_style is not None:
            # Sent as an upload it would stop being drawn again; the collection's
            # sync draws it and sends it to the copies lacking it.
            reason = "keeps its generated art, which its next sync sends"
        else:
            await self._queue(
                target,
                present(target.selected_download(), "The saved selection"),
                _restore_reason(target) + (f"; {said}" if said else ""),
            )
            return
        await self.job.report(JobOutcome.SKIPPED, target.label, reason)

    async def _undecided(self, target: Target, notes: Notes) -> None:
        """Report a target that holds nothing and that no source decided.

        A source that failed may have decided, so the target is left unchecked
        for the next run to ask it again.
        """
        if notes.errors:
            await self.job.report(JobOutcome.ERROR, target.label, notes.text())
            return
        if notes.declined:
            await self.job.report(
                JobOutcome.SKIPPED,
                target.label,
                f"kept the local file: {notes.text()} (a source ranked above "
                f"{CURRENT_SELECTION_LABEL} would replace it)",
            )
        else:
            await self.job.report(JobOutcome.NO_MATCH, target.label, notes.text())
        self.checked.append(target)

    async def _act(self, target: Target, decision: Decision) -> None:
        """Adopt or queue what a source decided, and report it."""
        asset = target.asset
        saved = selection(asset)
        if (
            saved is not None
            and (saved.url or saved.youtube_id) == decision.value
            and not missing_deliveries(asset)
        ):
            await self.job.report(JobOutcome.SKIPPED, target.label, ALREADY_IN_PLACE)
            self.checked.append(target)
        elif decision.adopt is not None:
            await self._adopt(target, decision, decision.adopt)
        elif await self._queue(
            target,
            target.download(decision.value, poster_style=decision.poster_style),
            decision.reason,
        ):
            self.checked.append(target)

    async def _adopt(
        self,
        target: Target,
        decision: Decision,
        adopt: Callable[[PublicArtUrl], Awaitable[bool]],
    ) -> None:
        """Save a source's art as the selection of what is in place, and report it."""
        url = await public_art_url(decision.value, app_config=self.services.app_config)
        if url is None:
            await self.job.report(
                JobOutcome.SKIPPED,
                target.label,
                "the matching artwork's link is not a public link Overture can save",
            )
            return
        if not await adopt(url):
            await self.job.report(JobOutcome.SKIPPED, target.label, _CHANGED_MEANWHILE)
            return
        sent = "nothing uploaded"
        if target.collection is None:
            sent = "nothing downloaded"
            await emit_library_item_upserted(
                stored_id(target.title),
                self.job.publisher,
                database=self.services.database,
            )
        await self.job.report(
            JobOutcome.ADOPTED,
            target.label,
            f"{decision.reason}; selection saved, {sent}",
        )
        self.checked.append(target)

    async def _queue(self, target: Target, download: JobTarget, reason: str) -> bool:
        """Queue *download* for *target*, and report what happened to it.

        Returns:
            Whether the target ended with a download queued, by this run or an
            identical earlier request.
        """

        async def queue() -> bool | None:
            queued = await queue_download(
                target,
                download,
                downloads=self.services.downloads,
                asset_locks=self.services.asset_locks,
                database=self.services.database,
            )
            if queued is None:
                return None
            if queued.created:
                self.follow(queued.download, target.label)
            return queued.created

        # A stop must find every download the run queued, to cancel it.
        created = await attempt(f"Queueing {target.label}", finish(queue()))
        if isinstance(created, Failure):
            await self.job.report(
                JobOutcome.ERROR,
                target.label,
                f"could not queue the download ({reason}): {created.reason}",
            )
            return False
        if created:
            await self.job.report(JobOutcome.QUEUED, target.label, reason)
            return True
        why = (
            "not queued: the selection changed during the run"
            if created is None
            else "an identical download is already queued or running"
        )
        await self.job.report(JobOutcome.SKIPPED, target.label, f"{reason}; {why}")
        return created is not None


def _restore_reason(target: Target) -> str:
    if target.collection is not None:
        return "restores the saved selection"
    missing = (
        "missing" if local_file(target.asset) is None else "replaced outside Overture"
    )
    return f"restores the saved selection; local file {missing}"
