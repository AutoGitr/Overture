"""Sync collections, their complete membership and their TMDB matches."""

lazy import logging
lazy from collections.abc import Collection, Mapping, Sequence
lazy from dataclasses import dataclass

lazy from sqlmodel.ext.asyncio.session import AsyncSession

lazy from overture.db.ledger import (
    Destination,
    Evidence,
    FileFacts,
    delivery,
    file_facts,
    observe,
    read_asset,
    record_file,
)
lazy from overture.db.models.media_collection import (
    CollectionCopy,
    CollectionLibrary,
    MediaCollection,
)
lazy from overture.db.models.settings import get_app_settings
lazy from overture.db.session import Database
lazy from overture.db.stored import stored_id
lazy from overture.domain import (
    ArtType,
    CollectionKind,
    CollectionOrder,
    DeliveryChannel,
    JobOutcome,
    MediaType,
    ServerAsset,
)
lazy from overture.jobs.runner import ManagedJob
lazy from overture.media_servers.adapters import ServerCollection
lazy from overture.media_servers.collections import (
    UploadThemes,
)
lazy from overture.media_servers.errors import MediaServerError
lazy from overture.media_servers.registry import Provider, ProviderRegistry, log_server
lazy from overture.repositories.collections import CollectionRepository
lazy from overture.repositories.copies import CopyRepository, ServerItemFacts
lazy from overture.services.collection_policy.copies import (
    CopyKey,
    held_copies,
)
lazy from overture.services.collection_policy.destinations import place_collection
lazy from overture.services.collection_policy.locks import (
    COLLECTIONS_LOCK,
    collection_lock,
)
lazy from overture.services.downloads.queue import DownloadQueue
lazy from overture.services.needs import apply_needs
lazy from overture.services.servers.copies import ServerCopies
lazy from overture.services.storage.collection_folders import (
    collection_folder,
    inspect_theme_file,
)
lazy from overture.utils.errors import ConflictError
lazy from overture.utils.locks import KeyedLock
lazy from overture.utils.threads import owned_thread
lazy from overture.ws.events import EventPublisher

logger = logging.getLogger(__name__)


@dataclass(slots=True, frozen=True)
class ListedCopy:
    """One collection a server lists."""

    server_id: int
    collection: ServerCollection

    @property
    def key(self) -> CopyKey:
        """The server and collection that identify the copy."""
        return CopyKey(self.server_id, self.collection.id)


@dataclass(slots=True, frozen=True)
class _Observation:
    """What a sync read of one copy's asset: its evidence, or a file it found."""

    kind: ServerAsset
    destination: Destination
    evidence: Evidence
    #: What the server names its current image or theme by.
    ref: str | None
    #: The theme file found in a server's collection folder, or ``None``.
    file: FileFacts | None = None


def by_row(
    listed: Sequence[ListedCopy],
    rows: Sequence[MediaCollection],
    server_order: Sequence[int],
) -> list[tuple[MediaCollection | None, list[ListedCopy]]]:
    """Group server collections by the row that owns them, lead copy first.

    A collection across libraries or servers has a copy in each Plex library
    and on each server, so a row's copies are stored together; one unknown to
    Overture stands alone. The lead copy is the one on the earliest server in
    *server_order*, as everywhere else.
    """
    owners = {CopyKey.of(copy): row for row in rows for copy in row.placed}
    grouped: dict[int, tuple[MediaCollection, list[ListedCopy]]] = {}
    alone: list[tuple[MediaCollection | None, list[ListedCopy]]] = []
    for copy in listed:
        owner = owners.get(copy.key)
        if owner is None:
            alone.append((None, [copy]))
        else:
            grouped.setdefault(stored_id(owner), (owner, []))[1].append(copy)
    for row, copies in grouped.values():
        order = [CopyKey.of(copy) for copy in held_copies(row, server_order)]
        copies.sort(key=lambda copy: order.index(copy.key))
    return [*grouped.values(), *alone]


def _spanned(
    listed: ListedCopy, items: Mapping[tuple[int, str], ServerItemFacts]
) -> dict[str, MediaType]:
    """The libraries a server collection holds members of, and what each holds.

    Plex names a collection's library; Jellyfin and Emby keep collections
    outside theirs, so its members say.
    """
    collection = listed.collection
    if collection.library_id is not None and collection.media_type is not None:
        return {collection.library_id: collection.media_type}
    return {
        item.library_id: item.media_type
        for identity in collection.member_ids
        if (item := items.get((listed.server_id, identity))) is not None
    }


def _store_copy(
    row: MediaCollection, listed: ListedCopy, libraries: Mapping[str, MediaType]
) -> None:
    """Record a server collection as *row*'s copy there.

    What a managed collection spans is Overture's choice; one Overture does not
    manage spans the *libraries* its members are in, and an emptied one stays
    where it was.
    """
    collection = listed.collection
    copy = next((each for each in row.placed if CopyKey.of(each) == listed.key), None)
    if copy is None:
        copy = CollectionCopy(server_id=listed.server_id, server_item_id=collection.id)
        row.copies.append(copy)
    copy.server_path, copy.smart = collection.path, collection.smart
    if row.rule is not None or not libraries:
        return
    held = {part.library_id: part for part in copy.libraries}
    copy.libraries = [
        held.get(library_id)
        or CollectionLibrary(library_id=library_id, media_type=media_type)
        for library_id, media_type in libraries.items()
    ]


@dataclass(slots=True, frozen=True, kw_only=True)
class _Known:
    """What Overture held when a collection sync began."""

    #: Whether a collection no rule manages is read in from its server.
    import_unmanaged: bool
    #: Every stored title of the synced servers, by server and server item ID.
    items: dict[tuple[int, str], ServerItemFacts]
    rows: list[MediaCollection]
    #: Titles of managed collections still without a copy on a server, which
    #: take over that server's collection of their title when they sync.
    awaited: set[tuple[int, str]]


class CollectionSync:
    """Mirror collections while preserving manual choices and inaccessible files."""

    def __init__(
        self,
        *,
        publisher: EventPublisher,
        database: Database,
        downloads: DownloadQueue,
        asset_locks: KeyedLock[int | str],
        provider_registry: ProviderRegistry,
        checks: ServerCopies,
    ) -> None:
        self._publisher = publisher
        self._database = database
        self._downloads = downloads
        self._asset_locks = asset_locks
        self._provider_registry = provider_registry
        self._checks = checks

    async def run(
        self,
        job: ManagedJob,
        providers: Sequence[Provider],
        *,
        library_ids: list[str] | None,
    ) -> None:
        """Refresh what *providers*' servers hold.

        Only those servers' copies are read; another server's copies stay as
        the last sync of it left them.
        """
        if not providers:
            return
        async with self._asset_locks.acquire(COLLECTIONS_LOCK):
            listed, providers = await _list_copies(job, providers)
            if not providers:
                return
            by_server = {provider.server_id: provider for provider in providers}
            known = await self._read_known(providers)
            identified = 0
            order = self._provider_registry.server_ids()
            for previous, copies in by_row(listed, known.rows, order):
                row = await self._sync_copies(
                    job,
                    previous,
                    copies,
                    known=known,
                    by_server=by_server,
                    library_ids=library_ids,
                )
                if row is None:
                    continue
                identified += row.tmdb_collection_id is not None
            seen = {copy.key for copy in listed}
            await self._reconcile_missing(job, by_server, seen, library_ids)
            self._publisher.publish("collections.changed")
        await job.report(
            JobOutcome.CHECKED,
            "Collections",
            f"{len(listed)} read from the servers, {identified} of them "
            "identified as TMDB collections",
            finished=False,
        )

    async def _read_known(self, providers: Sequence[Provider]) -> _Known:
        """Read what Overture holds of the servers' items and collections."""
        async with self._database.read_session() as session:
            import_unmanaged = (
                await get_app_settings(session)
            ).collection_import_unmanaged
            items = {
                (provider.server_id, identity): facts
                for provider in providers
                for identity, facts in (
                    await CopyRepository(session).facts_by_server_id(provider.server_id)
                ).items()
            }
            rows = await CollectionRepository(session).list_all()
        return _Known(
            import_unmanaged=import_unmanaged,
            items=items,
            rows=rows,
            awaited={
                (copy.server_id, row.title.casefold())
                for row in rows
                if row.rule is not None
                for copy in row.copies
                if copy.server_item_id is None
            },
        )

    async def _sync_copies(
        self,
        job: ManagedJob,
        previous: MediaCollection | None,
        copies: list[ListedCopy],
        *,
        known: _Known,
        by_server: Mapping[int, Provider],
        library_ids: list[str] | None,
    ) -> MediaCollection | None:
        """Store one collection from its servers' copies, or ``None`` when skipped."""
        lead = copies[0]
        if (
            previous is None
            and not known.import_unmanaged
            and (lead.server_id, lead.collection.title.casefold()) not in known.awaited
        ):
            return None
        members = list(
            {
                facts.id: facts
                for copy in copies
                for identity in copy.collection.member_ids
                if (facts := known.items.get((copy.server_id, identity)))
            }.values()
        )
        # Items no sync stored yet still count, as their server's own.
        unknown = {
            (copy.server_id, identity)
            for copy in copies
            for identity in copy.collection.member_ids
            if (copy.server_id, identity) not in known.items
        }
        spanned = [_spanned(copy, known.items) for copy in copies]
        # An emptied one stays where it was.
        library_types = {
            library_id: media_type
            for libraries in spanned
            for library_id, media_type in libraries.items()
        } or {
            part.library_id: part.media_type
            for part in (previous.libraries if previous else [])
        }
        # An empty BoxSet is in no library yet, so there is nothing to list.
        if not library_types or (
            library_ids and library_types.keys().isdisjoint(library_ids)
        ):
            return None
        async with self._asset_locks.acquire(
            collection_lock(previous.id)
            if previous
            else f"new-collection:{lead.server_id}:{lead.collection.id}"
        ):
            async with self._database.read_session() as session:
                current = await CollectionRepository(session).find_server(*lead.key)
            observations = [
                observation
                for copy in copies
                for observation in await self._observe(
                    current, copy, by_server[copy.server_id]
                )
            ]
            async with self._database.write_session() as session:
                row = await self._store(
                    CollectionRepository(session),
                    copies,
                    spanned=spanned,
                    movies=MediaType.MOVIE in library_types.values(),
                    members=members,
                    unknown=len(unknown),
                    synced=by_server.keys(),
                )
                self._record(row, observations)
                await apply_needs(session, collections=[row])
        if previous is None:
            await job.report(
                JobOutcome.ADDED,
                row.title,
                f"read from {by_server[lead.server_id].server.title} "
                f"with {row.child_count} titles; Overture does not manage it",
                finished=False,
                server=log_server(by_server[lead.server_id]),
            )
        return row

    def _cancel_downloads(self, session: AsyncSession, collection_id: int) -> None:
        self._downloads.cancel(
            session, lambda target: target.collection_id == collection_id
        )

    async def _reconcile_missing(
        self,
        job: ManagedJob,
        by_server: Mapping[int, Provider],
        seen: set[CopyKey],
        library_ids: list[str] | None,
    ) -> None:
        """Forget managed copies gone from synced servers and drop unmanaged rows."""
        async with self._database.read_session() as session:
            rows = [
                row
                for row in await CollectionRepository(session).list_all()
                if not library_ids or set(row.library_ids) & set(library_ids)
            ]
        unlisted = [
            copy for row in rows for copy in row.placed if CopyKey.of(copy) not in seen
        ]
        gone = {
            stored_id(copy)
            for provider in by_server.values()
            for copy in await _gone(
                job,
                provider,
                [copy for copy in unlisted if copy.server_id == provider.server_id],
            )
        }
        for row in rows:
            missing = [copy for copy in row.placed if copy.id in gone]
            if not missing:
                continue
            collection_id = stored_id(row)
            async with (
                self._asset_locks.acquire(collection_lock(collection_id)),
                self._database.write_session() as session,
            ):
                repo = CollectionRepository(session)
                if row.rule is not None:
                    # Overture keeps what it manages; the next rule sync
                    # puts the collection back on the server.
                    saved = await repo.forget_copies(
                        collection_id, {stored_id(copy) for copy in missing}
                    )
                    place_collection(saved, self._provider_registry)
                    session.add(saved)
                else:
                    self._cancel_downloads(session, collection_id)
                    await repo.delete_ids([collection_id])
            reason = (
                "gone from the server; Overture keeps it and its sync makes it again"
                if row.rule is not None
                else "gone from the server, so Overture forgets it"
            )
            for server_id in sorted({copy.server_id for copy in missing}):
                await job.report(
                    JobOutcome.REMOVED,
                    row.title,
                    reason,
                    finished=False,
                    server=log_server(by_server[server_id]),
                )

    async def _observe(
        self, current: MediaCollection | None, listed: ListedCopy, provider: Provider
    ) -> list[_Observation]:
        """Read what one server copy shows of each asset, with no transaction open."""
        copy = listed.collection
        upload = Destination(listed.server_id, copy.id, DeliveryChannel.UPLOAD)
        observations = [
            _Observation(
                art_type.server_asset,
                upload,
                await self._checks.image_evidence(
                    current, art_type, upload, provider, url
                ),
                ref=url,
            )
            for art_type, url in (
                (ArtType.POSTER, copy.thumb_url),
                (ArtType.BACKGROUND, copy.art_url),
            )
        ]
        themes = provider.collections.themes
        if isinstance(themes, UploadThemes):
            observations.append(
                _Observation(
                    ServerAsset.THEME,
                    upload,
                    await self._checks.theme_evidence(
                        current, upload, provider, copy.theme_id
                    ),
                    ref=copy.theme_id,
                )
            )
        elif themes is DeliveryChannel.FILE:
            folder = Destination(listed.server_id, copy.id, DeliveryChannel.FILE)
            known = (
                file_facts(delivery(read_asset(current, ServerAsset.THEME), folder))
                if current is not None
                else None
            )
            try:
                found = await owned_thread(
                    collection_folder, provider.server, copy.path
                )
                facts = await owned_thread(inspect_theme_file, found, known)
            except ConflictError, OSError:
                logger.debug("Collection theme folder unavailable: %s", copy.title)
            else:
                observations.append(
                    _Observation(
                        ServerAsset.THEME,
                        folder,
                        Evidence.SAME,
                        ref=None,
                        file=facts,
                    )
                )
        return observations

    def _record(
        self, row: MediaCollection, observations: Sequence[_Observation]
    ) -> None:
        """Place the collection's assets on its copies and record what each shows."""
        place_collection(row, self._provider_registry)
        for seen in observations:
            if seen.destination.channel is DeliveryChannel.FILE:
                record_file(
                    row,
                    seen.kind,
                    seen.file,
                    destination=seen.destination,
                )
            else:
                observe(
                    row,
                    seen.kind,
                    seen.destination,
                    seen.evidence,
                    ref=seen.ref,
                )

    @staticmethod
    async def _store(
        repository: CollectionRepository,
        listed: Sequence[ListedCopy],
        *,
        spanned: Sequence[Mapping[str, MediaType]],
        movies: bool,
        members: list[ServerItemFacts],
        unknown: int,
        synced: Collection[int],
    ) -> MediaCollection:
        """Store a collection from its server copies, the lead copy first.

        *spanned* gives each copy's libraries. The members of copies on servers
        outside *synced* stay as the last sync of those servers left them, and
        members chosen by hand stay until their server is sent them.
        """
        collection = listed[0].collection
        row = await repository.find_server(*listed[0].key) or MediaCollection(
            tmdb_collection_id=collection.tmdb_id if movies else None
        )
        row.sqlmodel_update(
            {
                "server_added_at": collection.added_at,
                "provider_tmdb_id": collection.tmdb_id,
            }
        )
        for copy, libraries in zip(listed, spanned, strict=True):
            _store_copy(row, copy, libraries)
        # What a managed one shows is Overture's choice, which its next sync sends.
        if row.rule is None:
            _store_choices(row, collection)
        repository.session.add(row)
        await repository.session.flush()
        row_id = stored_id(row)
        staying = {
            library_id
            for copy in row.copies
            if copy.server_id not in synced or row.awaits_members(copy)
            for library_id in copy.library_ids
        }
        kept = await repository.member_ids_in(row_id, staying) if staying else []
        member_ids = list(
            dict.fromkeys(
                [*(m.id for m in members if m.library_id not in staying), *kept]
            )
        )
        row.child_count = len(member_ids) + unknown
        await repository.replace_members(row_id, member_ids)
        return row


async def _list_copies(
    job: ManagedJob, providers: Sequence[Provider]
) -> tuple[list[ListedCopy], list[Provider]]:
    """Read every server's collections, reporting each server's count.

    Returns the copies listed and the servers that listed them. A server
    that does not answer is reported and left out, so none of its copies is
    taken for gone.
    """
    listed: list[ListedCopy] = []
    answered: list[Provider] = []
    for provider in providers:
        await job.report(
            JobOutcome.STARTED,
            "Collections",
            f"reading collections from {provider.server.title}",
            server=log_server(provider),
            finished=False,
        )
        try:
            found = await provider.collections.list_all()
        except MediaServerError as exc:
            await job.report(
                JobOutcome.ERROR,
                provider.server.title,
                str(exc),
                finished=False,
                server=log_server(provider),
            )
            continue
        answered.append(provider)
        listed += [ListedCopy(provider.server_id, collection) for collection in found]
        await job.report(
            JobOutcome.CHECKED,
            "Collections",
            f"{len(found)} listed on {provider.server.title}",
            server=log_server(provider),
            finished=False,
        )
    return listed, answered


async def _gone(
    job: ManagedJob, provider: Provider, unlisted: Sequence[CollectionCopy]
) -> list[CollectionCopy]:
    """The copies a server left out of its list that it says it does not hold.

    A server still starting can list only some of its collections, or none, so
    it is asked about each one. When it stops answering, none counts as gone.
    """
    try:
        return [
            copy
            for copy in unlisted
            if not await provider.collections.exists(copy.held_id)
        ]
    except MediaServerError as exc:
        await job.report(
            JobOutcome.ERROR,
            provider.server.title,
            str(exc),
            finished=False,
            server=log_server(provider),
        )
        return []


def _store_choices(row: MediaCollection, collection: ServerCollection) -> None:
    """Take the kind, title, summary and sorting the server holds."""
    row.kind = CollectionKind.SMART if collection.smart else CollectionKind.REGULAR
    if row.id is None or collection.summary != row.summary:
        row.summary_source = collection.summary
    row.sqlmodel_update(
        {
            "title": collection.title,
            "summary": collection.summary,
            "sort_title": collection.sort_title or row.sort_title,
        }
    )
    # Overture keeps orders the server cannot sort by as a custom order.
    computed = row.order_type not in {
        CollectionOrder.RELEASE_ASC,
        CollectionOrder.TITLE_ASC,
    }
    if collection.order_type is not None and not (
        collection.order_type is CollectionOrder.CUSTOM and computed
    ):
        row.order_type = collection.order_type
