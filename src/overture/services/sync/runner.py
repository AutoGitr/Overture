"""Sync execution isolated from the scheduler and job lifecycle manager."""

lazy import asyncio
lazy import logging
lazy from collections import Counter
lazy from collections.abc import Sequence
lazy from contextlib import AsyncExitStack
lazy from functools import partial
lazy from pathlib import Path
lazy from typing import Protocol

lazy from overture.domain import JobOutcome, MediaType, library_parts
lazy from overture.jobs.progress_log import Report
lazy from overture.jobs.runner import JobContext, ManagedJob, run_managed_job
lazy from overture.jobs.tally import JobTally
lazy from overture.media_servers.errors import MediaServerError
lazy from overture.media_servers.registry import Provider, ProviderRegistry, log_server
lazy from overture.services.sync.collection_sync import CollectionSync
lazy from overture.services.sync.reconciler import LibraryReconciler, ServerTurn
lazy from overture.services.sync.staging import StagedListing
lazy from overture.services.sync.tmdb_enrichment import TmdbEnrichment
lazy from overture.services.sync.tmdb_seasons import TmdbSeasonSync
lazy from overture.utils.failures import Failure, attempt
lazy from overture.utils.temporary import operation_directory

logger = logging.getLogger(__name__)


class CollectionGroupRunner(Protocol):
    """The collection groups, and single collections, a full sync can run."""

    async def names(self) -> list[str]:
        """Return the names of the groups a full sync runs."""
        ...

    async def sync(
        self, name: str, report: Report, *, library_ids: list[str] | None = None
    ) -> None:
        """Sync the group *name*, in *library_ids* only when given."""
        ...

    async def sync_collections(self, collection_ids: list[int], report: Report) -> None:
        """Sync the collections *collection_ids*."""
        ...


async def run_sync(
    context: JobContext,
    *,
    library_ids: list[str] | None = None,
    items: bool = True,
    include_collections: bool = True,
    collection_groups: list[str] | None = None,
    collection_ids: list[int] | None = None,
    provider_registry: ProviderRegistry,
    reconciler: LibraryReconciler,
    config_dir: Path,
    tmdb_seasons: TmdbSeasonSync,
    enrichment: TmdbEnrichment,
    collections: CollectionSync,
    groups: CollectionGroupRunner,
) -> None:
    """Run a full sync: reconcile the servers, then TMDB seasons, facts and collections.

    Every configured server is synced, or those holding *library_ids*. A
    server that cannot be reached is reported and left as it was, so none of
    its titles is taken for removed. Collections are every one the servers
    list, or only *collection_groups* and *collection_ids*; without *items*
    only they are synced, from what earlier syncs stored.

    Publishes lifecycle events (started -> progress* -> completed | stopped |
    failed) through the managed job context, which also owns snapshot
    persistence for reconnect restore.
    """
    async with run_managed_job(context, JobTally()) as job:
        await job.started()
        if job.stop_requested():
            return
        servers = await _reachable(job, provider_registry, library_ids)

        async def sync() -> None:
            synced = servers
            if items:
                tmdb_items = await tmdb_seasons.targets()
                synced = await _sync_with_providers(
                    job,
                    servers,
                    provider_registry.server_ids(),
                    reconciler,
                    library_ids=library_ids,
                    config_dir=config_dir,
                    tmdb_count=len(tmdb_items),
                )
                await tmdb_seasons.run(tmdb_items, job)
            # Criteria test TMDB facts, whatever the run then syncs.
            await enrichment.run(job, library_ids=library_ids)
            if include_collections:
                await collections.run(job, synced, library_ids=library_ids)
            # Having read what the servers hold, make them match what Overture
            # manages: every group, or only the chosen groups and collections.
            if not provider_registry.collections_supported:
                return
            if include_collections or collection_groups:
                await _sync_groups(
                    job,
                    groups,
                    None if include_collections else collection_groups,
                    library_ids,
                )
            if collection_ids and not job.stop_requested():
                await groups.sync_collections(collection_ids, job.report)

        # A stop must interrupt provider calls and rate-limit waits as well
        # as the loops between them. Each writer rolls back on cancellation.
        worker = asyncio.create_task(sync())
        stopper = asyncio.create_task(context.stop_event.wait())
        try:
            await asyncio.wait((worker, stopper), return_when=asyncio.FIRST_COMPLETED)
            if job.stop_requested():
                worker.cancel()
            await worker
        except asyncio.CancelledError:
            if not job.stop_requested():
                raise
        finally:
            worker.cancel()
            stopper.cancel()
            await asyncio.gather(worker, stopper, return_exceptions=True)


async def _sync_groups(
    job: ManagedJob[JobTally],
    groups: CollectionGroupRunner,
    names: list[str] | None,
    library_ids: list[str] | None,
) -> None:
    """Run each group's set and sync its collections.

    Without *names* every group is synced; *library_ids* limits each group
    to its collections in those libraries.
    """
    existing = await groups.names()
    for name in existing if names is None else names:
        if job.stop_requested():
            return
        if name not in existing:
            continue
        synced = await attempt(
            f"Syncing the group {name}",
            groups.sync(name, job.report, library_ids=library_ids),
        )
        if isinstance(synced, Failure):
            await job.report(
                JobOutcome.ERROR, f"Group {name}", synced.reason, finished=False
            )


async def _reachable(
    job: ManagedJob[JobTally],
    provider_registry: ProviderRegistry,
    library_ids: list[str] | None,
) -> list[Provider]:
    """The servers to sync, the lead first, reporting each one that is down.

    Raises:
        MediaServerError: When none of them can be reached.
    """
    wanted = (
        None
        if library_ids is None
        else {
            parts.server_id
            for library_id in library_ids
            if (parts := library_parts(library_id))
        }
    )
    reachable: list[Provider] = []
    failure: MediaServerError | None = None
    for provider in provider_registry.providers():
        if wanted is not None and provider.server_id not in wanted:
            continue
        try:
            await provider_registry.require_reachable(provider.server_id)
        except MediaServerError as exc:
            failure = exc
            await _report_down(job, provider, exc)
            continue
        reachable.append(provider)
    if not reachable and failure is not None:
        raise failure
    return reachable


async def _report_down(
    job: ManagedJob[JobTally], provider: Provider, exc: MediaServerError
) -> None:
    """Report a server the run leaves out because it did not answer."""
    await job.report(
        JobOutcome.ERROR,
        provider.server.title,
        str(exc),
        finished=False,
        server=log_server(provider),
    )


async def _stage(
    job: ManagedJob[JobTally],
    provider: Provider,
    listing: StagedListing,
    reconciler: LibraryReconciler,
    library_ids: list[str] | None,
) -> bool:
    """Read one server's complete listing into *listing*.

    Returns:
        False when the run was stopped before the listing was complete.

    Raises:
        MediaServerError: When the server fails while it is listed.
    """
    await reconciler.record_libraries(provider.server_id, await provider.get_sections())
    async for batch in provider.iter_items(library_ids=library_ids):
        if job.stop_requested():
            return False
        await reconciler.fill_deferred_directors(provider, batch)
        await listing.append(batch)
        await job.read(len(batch))
    return True


async def _sync_with_providers(
    job: ManagedJob[JobTally],
    providers: Sequence[Provider],
    server_order: Sequence[int],
    reconciler: LibraryReconciler,
    *,
    library_ids: list[str] | None,
    config_dir: Path,
    tmdb_count: int,
) -> list[Provider]:
    """Stage every server's complete listing, then reconcile them lead first.

    The run counts the staged server items and planned TMDB shows, with its
    total fixed before the first item is reconciled. A server that fails
    while it is listed is reported and left as it was, as one found down
    before the run is. Returns the servers whose listing was read.

    Raises:
        MediaServerError: When no server could be listed.
    """
    moves: Counter[tuple[str, MediaType, str]] = Counter()
    with operation_directory(config_dir) as directory:
        listings: list[tuple[Provider, StagedListing]] = []
        failure: MediaServerError | None = None
        async with AsyncExitStack() as staged:
            for provider in providers:
                await job.report(
                    JobOutcome.STARTED,
                    "Sync",
                    f"reading libraries from {provider.server.title}",
                    server=log_server(provider),
                    finished=False,
                )
                listing = await staged.enter_async_context(
                    StagedListing(directory / f"server-{provider.server_id}.sqlite")
                )
                try:
                    complete = await _stage(
                        job, provider, listing, reconciler, library_ids
                    )
                except MediaServerError as exc:
                    failure = exc
                    await _report_down(job, provider, exc)
                    continue
                if not complete:
                    return [staged_provider for staged_provider, _ in listings]
                listings.append((provider, listing))
            if not listings and failure is not None:
                raise failure
            read = [provider for provider, _ in listings]
            total = sum([await listing.count() for _, listing in listings])
            await job.planned(total + tmdb_count)
            for provider, listing in listings:
                position = server_order.index(provider.server_id)
                result = await reconciler.sync_staged(
                    listing,
                    ServerTurn(provider.server_id, frozenset(server_order[:position])),
                    library_ids=library_ids,
                    report=partial(job.report, server=log_server(provider)),
                    stop_check=job.stop_requested,
                )
                moves += result.library_moves
                if job.stop_requested():
                    # A stopped run saw only some of the moves.
                    return read
    for library_id, successor in await reconciler.follow_moved_libraries(moves):
        await job.report(
            JobOutcome.STARTED,
            "Libraries",
            f"collections, sets and schedules of library {library_id} "
            f"now use {successor}, which holds its titles",
            finished=False,
        )
    return read
