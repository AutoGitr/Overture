"""Per-item matching, creation, and update reconciliation."""

lazy from collections.abc import Collection, Sequence
lazy from dataclasses import dataclass, field

lazy from sqlmodel.ext.asyncio.session import AsyncSession

lazy from overture.catalog_contract.contract import IDENTITY_FIELDS
lazy from overture.db.ledger import place_local
lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.models.media_item_copy import MediaItemCopy
lazy from overture.db.stored import stored_id
lazy from overture.domain import (
    CREDIT_KINDS,
    ITEM_ASSETS,
    STREAM_KINDS,
    AutoUnmonitor,
    MediaType,
    TermKind,
    guid_int,
)
lazy from overture.media_servers.adapters import (
    ServerItem,
    image_version,
)
lazy from overture.repositories.catalog import external_ids, ids_conflict
lazy from overture.repositories.copies import CopyRepository
lazy from overture.repositories.media_items import MediaItemRepository
lazy from overture.repositories.terms import TermRepository
lazy from overture.services.items.completion import auto_unmonitor_completed
lazy from overture.services.needs import apply_needs
lazy from overture.services.sync.art_urls import (
    ResolvedArtUrls,
    apply_provider_art_urls,
)
lazy from overture.services.sync.season_sync import upsert_seasons
lazy from overture.services.sync.tmdb_enrichment import record_tmdb_facts
lazy from overture.utils.path import folder_key
lazy from overture.utils.time import utc_now


@dataclass(slots=True)
class SyncItemResult:
    """What storing one server item did."""

    item_id: int
    created: bool = False
    #: What changed on a title stored before, in words for the sync log.
    changes: list[str] = field(default_factory=list[str])
    #: Libraries the title was held in before, which its library may succeed.
    left_libraries: tuple[str, ...] = ()


def visible_item_fields(item: MediaItem) -> tuple[object, ...]:
    """Return sidebar-relevant media-item fields for change detection."""
    return (
        item.media_type,
        item.title,
        item.sort_title,
        item.year,
        item.tmdb_id,
        item.tvdb_id,
        item.imdb_id,
        item.tmdb_collection_id,
        item.folder_path,
        item.monitored,
        item.studio,
        item.last_matched_at,
        item.created_at,
        item.server_added_at,
        item.server_removed_at,
    )


async def find_existing_item(
    session: AsyncSession,
    server_id: int,
    server_item: ServerItem,
    claimed: Collection[int],
) -> MediaItem | None:
    """Find the title a server's item is a copy of, among those not *claimed*.

    The title the server already keeps it as comes first, unless the server
    now names it another title; then the title in its folder; then one
    with its IDs.
    """
    media_items = MediaItemRepository(session)
    kept = await media_items.find_by_copy(
        server_id, server_item.id, server_item.media_type
    )
    if (
        kept is not None
        and kept.id not in claimed
        and not _has_metadata_conflict(kept, server_item)
    ):
        return kept
    if server_item.folder_path:
        for item in await media_items.find_by_folder_path(
            server_item.folder_path, server_item.media_type
        ):
            if item.id not in claimed:
                return item
    for item in await media_items.find_by_external_ids(
        _external_ids(server_item),
        server_item.media_type,
        server_id=server_id,
        folder_path=server_item.folder_path,
    ):
        if item.id not in claimed:
            return item
    return None


async def find_kept_items(
    session: AsyncSession, server_id: int, server_items: Sequence[ServerItem]
) -> dict[tuple[str, MediaType], MediaItem]:
    """Return the titles the server keeps its items as, where it still names them.

    For each item it is the title :meth:`find_existing_item` finds first,
    found for many items in one read; the titles are only identified.
    """
    kept = await MediaItemRepository(session).find_by_copies(
        server_id, [server_item.id for server_item in server_items]
    )
    return {
        (server_item.id, server_item.media_type): item
        for server_item in server_items
        if (item := kept.get((server_item.id, server_item.media_type))) is not None
        and not _has_metadata_conflict(item, server_item)
    }


async def sync_item(
    session: AsyncSession,
    server_item: ServerItem,
    resolved: ResolvedArtUrls,
    known: MediaItem | None,
    *,
    server_id: int,
    earlier: Collection[int],
    auto_unmonitor: AutoUnmonitor,
) -> SyncItemResult:
    """Record a server's copy of a title, and let the lead copy describe it.

    The lead server is the first in MEDIA_SERVERS that lists the title: this
    one unless one of the *earlier* servers does. Only values that differ are
    written, so an unchanged title commits an empty transaction; the caller
    stamps it as synced.

    A title chosen from TMDB has never been linked to a server item: its
    selections are the user's, so the server only fills empty slots. On
    the sync that first gives it a folder the server fills none, so every
    selection it holds then is one to download.
    """
    item = known
    if item is None:
        item = MediaItem(media_type=server_item.media_type, title=server_item.title)
        session.add(item)
        await session.flush()
    elif item.folder_path is None and server_item.folder_path is not None:
        resolved = {}
    before = visible_item_fields(item)
    copy = await record_copy(session, item, server_id, server_item, earlier)
    item.server_removed_at = None
    described = copy.lead or item.folder_path is None
    changed: frozenset[TermKind] = frozenset()
    art_pulled = moved = False
    if described:
        moved = item.folder_path != server_item.folder_path
        changed = await _describe(session, item, server_item, copy)
        place_local(item, ITEM_ASSETS, folder=item.folder_path is not None, moved=moved)
        art_pulled = apply_provider_art_urls(
            item, server_item, resolved, only_missing=not copy.replaced
        )
    if server_item.media_type == MediaType.SHOW:
        await upsert_seasons(
            session,
            item,
            server_item.seasons,
            resolved,
            server_id=server_id,
            lead=copy.lead,
            only_missing_art=not copy.replaced,
            moved=moved,
        )
    if described:
        await apply_needs(session, items=[item])
        await auto_unmonitor_completed(session, item, policy=auto_unmonitor)
    session.add(item)
    metadata = TermKind.DIRECTOR in changed or before != visible_item_fields(item)
    return SyncItemResult(
        item_id=stored_id(item),
        created=known is None,
        changes=[
            change
            for change, happened in (
                ("metadata", metadata),
                ("artwork selection from the server", art_pulled),
            )
            if happened
        ],
        left_libraries=copy.left,
    )


async def _describe(
    session: AsyncSession, item: MediaItem, server_item: ServerItem, copy: RecordedCopy
) -> frozenset[TermKind]:
    """Give a title the server's name, IDs and facts; the kinds of values changed."""
    item.folder_path = server_item.folder_path
    if server_item.title:
        item.title = server_item.title
    if server_item.year is not None and (item.year is None or copy.replaced):
        item.year = server_item.year
    changed = await apply_server_metadata(session, item, server_item)

    held, named = external_ids(item), _external_ids(server_item)
    # The lead server names the title, so a Fix Match there rematches
    # it, and the IDs of its previous match go with it.
    rematched = copy.lead and ids_conflict(held, named)
    ids = named if rematched else {**named, **held}
    for name in IDENTITY_FIELDS:
        setattr(item, name, ids.get(name))
    await apply_provider_collection(session, item, server_item)
    return changed


@dataclass(slots=True, frozen=True)
class RecordedCopy:
    """What recording a server's copy found of the copy it had recorded before."""

    #: The server held the title under another item: what it shows for it
    #: replaces what it showed.
    replaced: bool
    #: Libraries the title was held in before, which this one may succeed:
    #: the server's own earlier library, or other servers' when it is new here.
    left: tuple[str, ...]
    #: No server earlier in MEDIA_SERVERS lists the title.
    lead: bool


async def record_copy(
    session: AsyncSession,
    item: MediaItem,
    server_id: int,
    server_item: ServerItem,
    earlier: Collection[int],
) -> RecordedCopy:
    """Record what a server keeps for its copy of *item*.

    A copy one of the *earlier* servers lists leads before this one.
    """
    copies = await CopyRepository(session).of_item(stored_id(item))
    copy = next((each for each in copies if each.server_id == server_id), None)
    replaced = copy is not None and copy.server_item_id != server_item.id
    left = tuple(
        each.library_id
        for each in (copies if copy is None else [copy])
        if each.library_id != server_item.library_id
    )
    lead = not any(
        each.server_id in earlier and each.removed_at is None for each in copies
    )
    if copy is None or replaced:
        await CopyRepository(session).release(
            server_id,
            server_item.id,
            media_type=item.media_type,
            keep=stored_id(item),
            now=utc_now(),
        )
    if copy is None:
        copy = MediaItemCopy(
            media_item_id=stored_id(item),
            server_id=server_id,
            media_type=item.media_type,
            server_item_id=server_item.id,
            library_id=server_item.library_id,
        )
    copy.server_item_id = server_item.id
    copy.library_id = server_item.library_id
    copy.removed_at = None
    copy.added_at = server_item.server_added_at
    copy.plays = server_item.plays
    copy.last_played_at = server_item.last_played_at
    copy.unplayed = server_item.unplayed
    copy.in_progress = server_item.in_progress
    copy.user_rating = server_item.user_rating
    copy.labels = list(server_item.labels)
    copy.poster_version = image_version(server_item.poster_url)
    copy.background_version = image_version(server_item.background_url)
    copy.credits_etag = server_item.credits_etag
    session.add(copy)
    await session.flush()
    return RecordedCopy(replaced, left, lead)


async def apply_server_metadata(
    session: AsyncSession, item: MediaItem, server_item: ServerItem
) -> frozenset[TermKind]:
    """Copy the lead server's description of a title, which criteria evaluate.

    Only movies have directors. Returns the kinds of values that changed.
    """
    movie = server_item.media_type == MediaType.MOVIE
    streams = server_item.streams
    changed = await TermRepository(session).assign(
        stored_id(item),
        {
            TermKind.GENRE: server_item.genres,
            TermKind.COUNTRY: server_item.countries,
            **{
                kind: sorted(streams.terms.get(kind, ())) if streams else ()
                for kind in STREAM_KINDS
            },
            **{
                kind: server_item.credits.get(kind, ())
                if movie or kind is not TermKind.DIRECTOR
                else ()
                for kind in CREDIT_KINDS
            },
        },
    )
    item.server_added_at = server_item.server_added_at
    item.sort_title = server_item.sort_title
    item.studio = server_item.studio
    item.content_rating = server_item.content_rating
    item.edition = server_item.edition
    item.critic_rating = server_item.critic_rating
    item.audience_rating = server_item.audience_rating
    item.user_rating = server_item.user_rating
    item.duration_seconds = server_item.duration_seconds
    item.plays = server_item.plays
    item.last_played_at = server_item.last_played_at
    item.unplayed = server_item.unplayed
    item.in_progress = server_item.in_progress
    item.release_date = server_item.release_date
    item.versions = server_item.versions
    item.hdr = streams.hdr if streams else None
    item.dolby_vision = streams.dolby_vision if streams else None
    item.hdr10_plus = streams.hdr10_plus if streams else None
    item.atmos = streams.atmos if streams else None
    item.file_size_bytes = streams.file_size_bytes if streams else None
    item.bitrate_kbps = streams.bitrate_kbps if streams else None
    return changed


async def apply_provider_collection(
    session: AsyncSession, item: MediaItem, server_item: ServerItem
) -> None:
    """Record the TMDB collection a server names for a movie, without a TMDB token.

    Jellyfin's TMDB plugin stores it among the movie's provider IDs. A
    rematched title drops the TMDB facts of its previous match.
    """
    if item.tmdb_checked_id is not None and item.tmdb_checked_id != item.tmdb_id:
        await record_tmdb_facts(session, item, None)
        item.tmdb_checked_id = None
    collection_id = guid_int(server_item.guids, "tmdbcollection")
    if item.media_type is MediaType.MOVIE and collection_id and item.tmdb_id:
        item.tmdb_collection_id = collection_id


def _external_ids(server_item: ServerItem) -> dict[str, int | str]:
    """The external IDs a server names an item by, under the names of a title's."""
    guids = server_item.guids
    named = {
        "tmdb_id": guid_int(guids, "tmdb"),
        "tvdb_id": guid_int(guids, "tvdb"),
        "imdb_id": guids.get("imdb"),
    }
    return {name: value for name, value in named.items() if value}


def _has_metadata_conflict(item: MediaItem, server_item: ServerItem) -> bool:
    """Whether the server names an ID or a folder the title holds a different one of."""
    return ids_conflict(external_ids(item), _external_ids(server_item)) or bool(
        server_item.folder_path
        and item.folder_path
        and folder_key(server_item.folder_path).lower()
        != folder_key(item.folder_path).lower()
    )
