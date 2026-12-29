"""Sync execution isolated from the scheduler and job lifecycle manager."""

lazy from collections import Counter
lazy from collections.abc import Awaitable, Callable
lazy from contextlib import AsyncExitStack
lazy from functools import partial
lazy from pathlib import Path
lazy from typing import Protocol

lazy from overture.domain import JobOutcome, MediaType, library_parts
lazy from overture.jobs.progress_log import Report
lazy from overture.jobs.runner import ManagedJob
lazy from overture.media_servers.errors import MediaServerError
lazy from overture.media_servers.registry import Provider, ProviderRegistry, log_server
lazy from overture.schemas.sync import SyncRunRequest
lazy from overture.services.sync.collection_sync import CollectionSync
lazy from overture.services.sync.reconciler import LibraryReconciler, ServerRun
lazy from overture.services.sync.staging import StagedListing
lazy from overture.services.sync.tmdb_enrichment import TmdbEnrichment
lazy from overture.utils.failures import Failure, attempt
lazy from overture.utils.temporary import operation_directory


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


class FullSync:
    """Reconciles the media servers, then TMDB facts and collections."""

    def __init__(
        self,
        *,
        provider_registry: ProviderRegistry,
        reconciler: LibraryReconciler,
        enrichment: TmdbEnrichment,
        collections: CollectionSync,
        groups: CollectionGroupRunner,
        config_dir: Path,
    ) -> None:
        self._provider_registry = provider_registry
        self._reconciler = reconciler
        self._enrichment = enrichment
        self._collections = collections
        self._groups = groups
        self._config_dir = config_dir

    async def run(self, job: ManagedJob, body: SyncRunRequest) -> None:
        """Sync what *body* asks for.

        Every configured server is synced, or those holding its libraries. A
        server that cannot be reached is reported and left as it was, so none
        of its titles is taken for removed. Without ``items`` only collections
        are synced, from what earlier syncs stored.

        Raises:
            MediaServerError: When no server answers.
        """
        library_ids = body.library_ids or None
        servers = await _answering(
            job, self._holding(library_ids), lambda server: server.require_reachable()
        )
        if body.items:
            servers = await self._sync_items(job, servers, library_ids)
        # Criteria test TMDB facts, whatever the run then syncs.
        await self._enrichment.run(job, library_ids=library_ids)
        if body.include_collections:
            await self._collections.run(job, servers, library_ids=library_ids)
        # Having read what the servers hold, make them match what Overture
        # manages: every group, or only the chosen groups and collections.
        if not self._provider_registry.configured:
            return
        existing = await self._groups.names()
        await self._sync_groups(
            job,
            existing
            if body.include_collections
            else [name for name in body.collection_groups or () if name in existing],
            library_ids,
        )
        if body.collection_ids:
            await self._groups.sync_collections(body.collection_ids, job.report)

    async def _sync_groups(
        self, job: ManagedJob, names: list[str], library_ids: list[str] | None
    ) -> None:
        """Run each group's set and sync its collections in *library_ids*."""
        for name in names:
            synced = await attempt(
                f"Syncing the group {name}",
                self._groups.sync(name, job.report, library_ids=library_ids),
            )
            if isinstance(synced, Failure):
                await job.report(
                    JobOutcome.ERROR, f"Group {name}", synced.reason, finished=False
                )

    def _holding(self, library_ids: list[str] | None) -> list[Provider]:
        """The servers holding *library_ids*, or every one, the lead first."""
        providers = self._provider_registry.providers()
        if library_ids is None:
            return providers
        holding = {
            parts.server_id
            for library_id in library_ids
            if (parts := library_parts(library_id))
        }
        return [provider for provider in providers if provider.server_id in holding]

    async def _sync_items(
        self, job: ManagedJob, providers: list[Provider], library_ids: list[str] | None
    ) -> list[Provider]:
        """Stage every server's complete listing, then reconcile them lead first.

        The run counts the staged server items, with its total fixed before the
        first one is reconciled. A server that fails while it is listed is left
        as it was. Returns the servers whose listing was read.
        """
        order = self._provider_registry.server_ids()
        listings: dict[int, StagedListing] = {}
        moves: Counter[tuple[str, MediaType, str]] = Counter()
        with operation_directory(self._config_dir) as directory:
            async with AsyncExitStack() as staged:

                async def stage(provider: Provider) -> None:
                    server_id = provider.server_id
                    listings[server_id] = await staged.enter_async_context(
                        StagedListing.at(Path(directory) / f"server-{server_id}.sqlite")
                    )
                    await self._stage(job, provider, listings[server_id], library_ids)

                providers = await _answering(job, providers, stage)
                await job.planned(
                    sum(
                        [
                            await listings[provider.server_id].count()
                            for provider in providers
                        ]
                    )
                )
                for provider in providers:
                    server_id = provider.server_id
                    run = ServerRun(
                        server_id,
                        partial(job.report, server=log_server(provider)),
                        frozenset(order[: order.index(server_id)]),
                    )
                    await self._reconciler.sync_staged(
                        listings[server_id], run, library_ids=library_ids
                    )
                    moves += run.moves
        for library_id, successor in await self._reconciler.follow_moved_libraries(
            moves
        ):
            await job.report(
                JobOutcome.STARTED,
                "Libraries",
                f"collections, sets and schedules of library {library_id} "
                f"now use {successor}, which holds its titles",
                finished=False,
            )
        return providers

    async def _stage(
        self,
        job: ManagedJob,
        provider: Provider,
        listing: StagedListing,
        library_ids: list[str] | None,
    ) -> None:
        """Read one server's complete listing into *listing*."""
        await job.report(
            JobOutcome.STARTED,
            "Sync",
            f"reading libraries from {provider.server.title}",
            server=log_server(provider),
            finished=False,
        )
        await self._reconciler.record_libraries(
            provider.server_id, await provider.get_sections()
        )
        async for batch in provider.iter_items(library_ids=library_ids):
            await self._reconciler.fill_deferred_credits(provider, batch)
            await listing.append(batch)
            await job.read(len(batch))


async def _answering(
    job: ManagedJob,
    providers: list[Provider],
    ask: Callable[[Provider], Awaitable[None]],
) -> list[Provider]:
    """The servers that answer *ask*, reporting each one that does not.

    Raises:
        MediaServerError: When none of them answers.
    """
    answering: list[Provider] = []
    failure: MediaServerError | None = None
    for provider in providers:
        try:
            await ask(provider)
        except MediaServerError as exc:
            failure = exc
            await job.report(
                JobOutcome.ERROR,
                provider.server.title,
                str(exc),
                finished=False,
                server=log_server(provider),
            )
        else:
            answering.append(provider)
    if failure is not None and not answering:
        raise failure
    return answering
