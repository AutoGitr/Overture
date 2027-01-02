"""Per-item matching, creation, and update reconciliation.

What a server's item makes of a title is worked out on the title's loaded
rows, with no database access, so the one set of rules both tells whether
anything differs (:func:`is_stored`) and makes it so (:func:`sync_item`).
"""

lazy from collections.abc import Collection, Iterable, Mapping, Sequence
lazy from dataclasses import dataclass, field

lazy from sqlmodel import inspect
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
lazy from overture.repositories.seasons import tracked_seasons
lazy from overture.repositories.terms import TermRepository, differing
lazy from overture.services.items.completion import unmonitor_completed
lazy from overture.services.needs import apply_needs
lazy from overture.services.sync.art_urls import (
    ResolvedArtUrls,
    apply_provider_art_urls,
)
lazy from overture.services.sync.season_sync import record_seasons
lazy from overture.services.sync.tmdb_enrichment import describe_from_tmdb
lazy from overture.utils.path import folder_key
lazy from overture.utils.time import utc_now


@dataclass(slots=True)
class SyncItemResult:
    """What storing one server item did."""

    #: The title it is stored as, with its copies and seasons.
    item: MediaItem
    created: bool = False
    #: What changed on a title stored before, in words for the sync log.
    changes: list[str] = field(default_factory=list[str])
    #: Libraries the title was held in before, which its library may succeed.
    left_libraries: tuple[str, ...] = ()
    #: A title known without a folder was given one.
    gained_folder: bool = False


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
    """Find the title a server's item is a copy of.

    The title the server already keeps it as comes first, unless the server
    now names it another title; then, among those not *claimed*, the title
    in its folder; then one with its IDs.
    """
    if kept := await find_kept_items(session, server_id, [server_item]):
        return kept[server_item.id, server_item.media_type]
    media_items = MediaItemRepository(session)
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
    """Return the titles the server keeps its items as, where it still names them."""
    kept = await MediaItemRepository(session).find_by_copies(
        server_id, [server_item.id for server_item in server_items]
    )
    return {
        (server_item.id, server_item.media_type): item
        for server_item in server_items
        if (item := kept.get((server_item.id, server_item.media_type))) is not None
        and not _has_metadata_conflict(item, server_item)
    }


@dataclass(slots=True, frozen=True)
class _Recorded:
    """What a server's item made of a title, beside the rows it changed."""

    #: The values the title is to hold, of each kind named.
    terms: Mapping[TermKind, Iterable[str]]
    #: The title took artwork the server shows.
    art_pulled: bool
    left_libraries: tuple[str, ...]


def _record(
    item: MediaItem,
    server_item: ServerItem,
    resolved: ResolvedArtUrls,
    *,
    server_id: int,
    earlier: Collection[int],
) -> _Recorded:
    """Record a server's copy of a title, and let the lead copy describe it.

    The lead server is the first in MEDIA_SERVERS that lists the title: this
    one unless one of the *earlier* servers does.

    A title chosen from TMDB has never been linked to a server item: its
    selections are the user's, so the server only fills empty slots. On
    the sync that first gives it a folder the server fills none, so every
    selection it holds then is one to download.
    """
    if _gains_folder(item, server_item):
        resolved = {}
    copy = _record_copy(item, server_id, server_item, earlier)
    item.server_removed_at = None
    terms: Mapping[TermKind, Iterable[str]] = {}
    art_pulled = moved = False
    if copy.lead or item.folder_path is None:
        moved = item.folder_path != server_item.folder_path
        terms = _describe(item, server_item, copy)
        place_local(item, ITEM_ASSETS, folder=item.folder_path is not None, moved=moved)
        art_pulled = apply_provider_art_urls(
            item, server_item, resolved, only_missing=not copy.replaced
        )
    if server_item.media_type == MediaType.SHOW:
        record_seasons(
            item,
            server_item.seasons,
            resolved,
            server_id=server_id,
            lead=copy.lead,
            only_missing_art=not copy.replaced,
            moved=moved,
        )
    return _Recorded(terms, art_pulled, copy.left)


def _gains_folder(item: MediaItem, server_item: ServerItem) -> bool:
    """Whether the server finds the folder of a stored title known without one."""
    return (
        item.id is not None
        and item.folder_path is None
        and server_item.folder_path is not None
    )


def is_stored(
    item: MediaItem,
    held: Mapping[TermKind, list[str]],
    server_item: ServerItem,
    resolved: ResolvedArtUrls,
    *,
    server_id: int,
    earlier: Collection[int],
    auto_unmonitor: AutoUnmonitor,
) -> bool:
    """Whether a title, holding the values *held*, is all :func:`sync_item` makes it.

    *item* is a row read for this alone: it takes what would be stored.
    """
    recorded = _record(
        item, server_item, resolved, server_id=server_id, earlier=earlier
    )
    return not (
        differing(held, recorded.terms)
        or unmonitor_completed(item, tracked_seasons(item), auto_unmonitor)
        or _edited(item)
    )


def _edited(item: MediaItem) -> bool:
    """Whether a title or a row it holds differs from what was read."""
    owners = [item, *item.seasons]
    assets = [asset for owner in owners for asset in owner.assets]
    rows = [
        *owners,
        *(copy for owner in owners for copy in owner.copies),
        *assets,
        *(delivery for asset in assets for delivery in asset.deliveries),
    ]
    return any(
        attribute.history.has_changes()
        for row in rows
        for attribute in inspect(row).attrs
    )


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
    """Store a server's item as the title *known*, or as a new one.

    *known* is loaded as :func:`find_existing_item` loads it. Only values that
    differ are written; the caller stamps the title as synced.
    """
    item = known or MediaItem(
        media_type=server_item.media_type,
        title=server_item.title,
        copies=[],
        seasons=[],
    )
    before, named = visible_item_fields(item), external_ids(item)
    gained_folder = _gains_folder(item, server_item)
    await CopyRepository(session).release(
        server_id,
        server_item.id,
        media_type=server_item.media_type,
        keep=item.id,
        now=utc_now(),
    )
    recorded = _record(
        item, server_item, resolved, server_id=server_id, earlier=earlier
    )
    session.add(item)
    await session.flush()
    changed = await TermRepository(session).assign(stored_id(item), recorded.terms)
    if known is None or named != external_ids(item):
        await apply_needs(session, items=[item])
    unmonitor_completed(item, tracked_seasons(item), auto_unmonitor)
    metadata = TermKind.DIRECTOR in changed or before != visible_item_fields(item)
    return SyncItemResult(
        item=item,
        created=known is None,
        changes=[
            change
            for change, happened in (
                ("metadata", metadata),
                ("artwork selection from the server", recorded.art_pulled),
            )
            if happened
        ],
        left_libraries=recorded.left_libraries,
        gained_folder=gained_folder,
    )


def _describe(
    item: MediaItem, server_item: ServerItem, copy: _RecordedCopy
) -> dict[TermKind, Iterable[str]]:
    """Give a title the server's name, IDs and facts; return its values."""
    item.folder_path = server_item.folder_path
    if server_item.title:
        item.title = server_item.title
    if server_item.year is not None and (item.year is None or copy.replaced):
        item.year = server_item.year
    terms = _describe_from_server(item, server_item)

    held, named = external_ids(item), _external_ids(server_item)
    # The lead server names the title, so a Fix Match there rematches
    # it, and the IDs of its previous match go with it.
    rematched = copy.lead and ids_conflict(held, named)
    ids = named if rematched else {**named, **held}
    for name in IDENTITY_FIELDS:
        setattr(item, name, ids.get(name))
    # A rematched title drops the TMDB facts of its previous match.
    if item.tmdb_checked_id not in {None, item.tmdb_id}:
        terms |= describe_from_tmdb(item, None)
        item.tmdb_checked_id = None
    # Jellyfin's TMDB plugin keeps a movie's TMDB collection among its IDs,
    # which needs no TMDB token.
    collection_id = guid_int(server_item.guids, "tmdbcollection")
    if item.media_type is MediaType.MOVIE and collection_id and item.tmdb_id:
        item.tmdb_collection_id = collection_id
    return terms


@dataclass(slots=True, frozen=True)
class _RecordedCopy:
    """What recording a server's copy found of the copy it had recorded before."""

    #: The server held the title under another item: what it shows for it
    #: replaces what it showed.
    replaced: bool
    #: Libraries the title was held in before, which this one may succeed:
    #: the server's own earlier library, or other servers' when it is new here.
    left: tuple[str, ...]
    #: No server earlier in MEDIA_SERVERS lists the title.
    lead: bool


def _record_copy(
    item: MediaItem, server_id: int, server_item: ServerItem, earlier: Collection[int]
) -> _RecordedCopy:
    """Record what a server keeps for its copy of *item*.

    A copy one of the *earlier* servers lists leads before this one.
    """
    copy = next((each for each in item.copies if each.server_id == server_id), None)
    replaced = copy is not None and copy.server_item_id != server_item.id
    left = tuple(
        each.library_id
        for each in (item.copies if copy is None else [copy])
        if each.library_id != server_item.library_id
    )
    lead = not any(
        each.server_id in earlier and each.removed_at is None for each in item.copies
    )
    if copy is None:
        copy = MediaItemCopy(
            server_id=server_id,
            media_type=item.media_type,
            server_item_id=server_item.id,
            library_id=server_item.library_id,
        )
        item.copies.append(copy)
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
    return _RecordedCopy(replaced, left, lead)


def _describe_from_server(
    item: MediaItem, server_item: ServerItem
) -> dict[TermKind, Iterable[str]]:
    """Give a title the facts criteria evaluate; return its values by kind.

    Only movies have directors.
    """
    movie = server_item.media_type == MediaType.MOVIE
    streams = server_item.streams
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
    return {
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
    }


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
