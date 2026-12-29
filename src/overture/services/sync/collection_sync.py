"""Sync collections, their complete membership and their TMDB matches."""

lazy import logging
lazy from collections.abc import Collection, Mapping, Sequence
lazy from dataclasses import dataclass
lazy from datetime import datetime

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
lazy from overture.db.models.media_collection import CollectionLibrary, MediaCollection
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
    lead_part,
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
lazy from overture.utils.time import utc_now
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
    owners = {
        (part.server_id, part.server_item_id): row
        for row in rows
        for part in row.libraries
        if part.server_item_id
    }
    grouped: dict[int, tuple[MediaCollection, list[ListedCopy]]] = {}
    alone: list[tuple[MediaCollection | None, list[ListedCopy]]] = []
    for copy in listed:
        owner = owners.get(copy.key)
        if owner is None:
            alone.append((None, [copy]))
        else:
            grouped.setdefault(stored_id(owner), (owner, []))[1].append(copy)
    for row, copies in grouped.values():
        order = [
            (part.server_id, part.server_item_id)
            for part in held_copies(row, server_order)
        ]
        copies.sort(
            key=lambda copy: order.index(copy.key) if copy.key in order else len(order)
        )
    return [*grouped.values(), *alone]


def _placement(
    copies: Sequence[ListedCopy],
    items: Mapping[tuple[int, str], ServerItemFacts],
    previous: MediaCollection | None,
) -> list[CollectionLibrary]:
    """The libraries these server collections hold members of.

    Plex names a collection's library; Jellyfin and Emby keep collections
    outside theirs, so its members say, and an emptied one stays where it was.
    """
    placed: dict[str, CollectionLibrary] = {}

    def place(library_id: str, media_type: MediaType, listed: ListedCopy) -> None:
        placed.setdefault(
            library_id,
            CollectionLibrary(
                library_id=library_id,
                media_type=media_type,
                server_id=listed.server_id,
                server_item_id=listed.collection.id,
                server_path=listed.collection.path,
            ),
        )

    for listed in copies:
        copy = listed.collection
        if copy.library_id is not None and copy.media_type is not None:
            place(copy.library_id, copy.media_type, listed)
            continue
        for identity in copy.member_ids:
            if (item := items.get((listed.server_id, identity))) is not None:
                place(item.library_id, item.media_type, listed)
    if placed or previous is None:
        return list(placed.values())
    return [part for part in previous.libraries if part.server_item_id is not None]


def _store_placement(
    row: MediaCollection, placement: Sequence[CollectionLibrary]
) -> None:
    """Make these the libraries of a collection Overture does not manage."""
    parts = {part.library_id: part for part in row.libraries}
    row.libraries = [
        parts.get(placed.library_id)
        or CollectionLibrary(
            library_id=placed.library_id,
            media_type=placed.media_type,
            server_id=placed.server_id,
        )
        for placed in placement
    ]
    for part, placed in zip(row.libraries, placement, strict=True):
        part.server_item_id = placed.server_item_id
        part.server_path = placed.server_path


def _store_paths(row: MediaCollection, placement: Sequence[CollectionLibrary]) -> None:
    """Note where each server keeps the copies of a collection Overture manages."""
    paths = {
        (placed.server_id, placed.server_item_id): placed.server_path
        for placed in placement
    }
    for part in row.libraries:
        if (
            part.server_item_id is not None
            and (key := (part.server_id, part.server_item_id)) in paths
        ):
            part.server_path = paths[key]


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
            server_order = self._provider_registry.server_ids()
            for previous, copies in by_row(listed, known.rows, server_order):
                row = await self._sync_copies(
                    job,
                    previous,
                    copies,
                    known=known,
                    by_server=by_server,
                    library_ids=library_ids,
                    server_order=server_order,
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
                (part.server_id, row.title.casefold())
                for row in rows
                if row.rule is not None
                for part in row.libraries
                if part.server_item_id is None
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
        server_order: Sequence[int],
    ) -> MediaCollection | None:
        """Store one collection from its servers' copies, or ``None`` when skipped."""
        lead = copies[0]
        # The lead copy's images, kind and theme stand for the collection; a
        # sync without the lead's server leaves them.
        leads = previous is None or (
            (part := lead_part(previous, server_order)) is not None
            and (part.server_id, part.server_item_id) == lead.key
        )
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
        placement = _placement(copies, known.items, previous)
        # An empty BoxSet is in no library yet, so there is nothing to list.
        if not placement or (
            library_ids and not {p.library_id for p in placement} & set(library_ids)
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
                    placement=placement,
                    members=members,
                    unknown=len(unknown),
                    leads=leads,
                    synced=by_server.keys(),
                    now=utc_now(),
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
        """Forget managed copies missing from synced servers and drop unmanaged rows."""
        async with self._database.read_session() as session:
            rows = {
                row.id: (row, missing)
                for row in await CollectionRepository(session).list_all()
                if row.id is not None
                and (
                    missing := {
                        key
                        for part in row.copies
                        if part.server_id in by_server
                        and (key := (part.server_id, part.copy_id)) not in seen
                    }
                )
                and (not library_ids or set(row.library_ids) & set(library_ids))
            }
        for collection_id, (row, missing) in rows.items():
            async with (
                self._asset_locks.acquire(collection_lock(collection_id)),
                self._database.write_session() as session,
            ):
                repo = CollectionRepository(session)
                if row.rule is not None:
                    # Overture keeps what it manages; the next rule sync
                    # puts the collection back on the server.
                    saved = await repo.clear_server_copies(
                        collection_id, utc_now(), missing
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
            for server_id in sorted({server_id for server_id, _ in missing}):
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
        placement: Sequence[CollectionLibrary],
        members: list[ServerItemFacts],
        unknown: int,
        leads: bool,
        synced: Collection[int],
        now: datetime,
    ) -> MediaCollection:
        """Store a collection from its server copies, the lead copy first.

        Only the lead copy, when *leads*, says the collection's kind. Members
        held in the libraries of copies on servers outside *synced* stay, as
        the last sync of those servers left them.
        """
        collection = listed[0].collection
        row = await repository.find_server(*listed[0].key) or MediaCollection(
            tmdb_collection_id=collection.tmdb_id
            if any(placed.media_type is MediaType.MOVIE for placed in placement)
            else None,
        )
        elsewhere = {
            part.library_id for part in row.libraries if part.server_id not in synced
        }
        if leads and row.kind is not CollectionKind.SEPARATOR:
            # A separator is Overture's, an empty collection to the server.
            row.kind = (
                CollectionKind.SMART if collection.smart else CollectionKind.REGULAR
            )
        row.sqlmodel_update(
            {
                "server_added_at": collection.added_at,
                "provider_tmdb_id": collection.tmdb_id,
                "updated_at": now,
            }
        )
        # What a managed collection spans and shows is Overture's choice, which its
        # next sync sends; otherwise it is wherever the server's members are.
        if row.rule is not None:
            _store_paths(row, placement)
        else:
            _store_placement(row, placement)
            _store_choices(row, collection)
        repository.session.add(row)
        await repository.session.flush()
        row_id = stored_id(row)
        if not row.unsynced_members:
            kept = (
                await repository.member_ids_in(row_id, elsewhere) if elsewhere else []
            )
            member_ids = list(dict.fromkeys([*(m.id for m in members), *kept]))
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


def _store_choices(row: MediaCollection, collection: ServerCollection) -> None:
    """Take the title, summary, sorting and visibility the server holds."""
    if row.id is None or collection.summary != row.summary:
        row.summary_source = collection.summary
    row.sqlmodel_update(
        {
            "title": collection.title,
            "summary": collection.summary,
            "sort_title": collection.sort_title or row.sort_title,
        }
    )
    if collection.collection_mode is not None:
        row.collection_mode = collection.collection_mode
    if collection.collection_filtering is not None:
        row.collection_filtering = collection.collection_filtering
    # Overture keeps orders the server cannot sort by as a custom order.
    computed = row.order_type not in {
        CollectionOrder.RELEASE_ASC,
        CollectionOrder.TITLE_ASC,
    }
    if collection.order_type is not None and not (
        collection.order_type is CollectionOrder.CUSTOM and computed
    ):
        row.order_type = collection.order_type
