"""What an Assets run decides on, and the plan that orders it.

A target is one asset of a title, a season or a collection. Every target in
the run's scope is planned before the first is visited: decided from the
database alone, or kept, as IDs, for a visit that reads its files and asks
its sources. Titles are visited before collections, each by title.
"""

lazy from collections import Counter
lazy from collections.abc import (
    AsyncIterator,
    Awaitable,
    Callable,
    Iterator,
    Sequence,
)
lazy from dataclasses import dataclass, field
lazy from datetime import datetime, timedelta
lazy from itertools import batched

lazy from sqlmodel.ext.asyncio.session import AsyncSession

lazy from overture.db.ledger import missing_deliveries, read_asset, selection
lazy from overture.db.models.asset import Asset, shows_something
lazy from overture.db.models.media_collection import MediaCollection
lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.models.season import Season
lazy from overture.db.session import CHUNK_SIZE, PAGE_SIZE, Database
lazy from overture.db.stored import stored_id
lazy from overture.domain import (
    CURRENT_SELECTION_LABEL,
    ArtRunSource,
    CatalogMediaType,
    JobOutcome,
    MediaSortKey,
    MediaType,
    RunSource,
    ServerAsset,
    ThemeRunSource,
    media_sort_key,
)
lazy from overture.repositories.collections import CollectionRepository
lazy from overture.repositories.media_items import MediaItemRepository
lazy from overture.repositories.seasons import SeasonRepository
lazy from overture.schemas.asset_runs import ArtRunRequest, ThemeRunRequest
lazy from overture.services.catalog.index import (
    CATALOG_THEMES_ONLY,
    NO_THEME,
    THEME_NOT_NEEDED,
    CatalogIndex,
    CatalogPick,
)
lazy from overture.services.downloads.targets import (
    Target,
    catalog_pick,
    collection_targets,
    title_targets,
)
lazy from overture.utils.text import count_label
lazy from overture.utils.time import utc_now

type RunParams = ArtRunRequest | ThemeRunRequest

#: One planned target of an owner: its asset kind and, for a season poster,
#: the season.
type Slot = tuple[ServerAsset, int | None]

#: Why a target that holds nothing has no source to ask.
NO_SOURCES = f"no source besides {CURRENT_SELECTION_LABEL} is chosen"

#: Why a saved selection on disk was kept without asking a source.
SAVED_SELECTION = (
    f"saved selection kept; no source is ranked above {CURRENT_SELECTION_LABEL}"
)
#: Why a theme in place that nothing selects was kept without asking a source.
KEPT_IN_PLACE = (
    f"kept the theme in place; no source is ranked above {CURRENT_SELECTION_LABEL}"
)


def holds(asset: Asset) -> bool:
    """Whether a slot holds what Current selection stands for.

    That is its saved selection, or a theme in place, Overture's or not. Art
    in place that nothing selects is not held: the sources identify it.
    """
    return selection(asset) is not None or (
        asset.kind is ServerAsset.THEME
        and any(shows_something(seen) for seen in asset.deliveries)
    )


def kept_reason(*, saved: bool, said: str | None) -> str:
    """Why a slot keeps what it holds.

    *said* is what the sources asked to replace it found, ``None`` when none
    was asked.
    """
    if said is None:
        return SAVED_SELECTION if saved else KEPT_IN_PLACE
    held = "saved selection kept" if saved else "kept the theme in place"
    return f"{held}: {said}" if said else held


#: What one target came to without being visited: its outcome and the reason.
type PlannedOutcome = tuple[JobOutcome, str]


def planned_outcome(
    params: RunParams, target: Target, catalog: CatalogPick | None
) -> PlannedOutcome | None:
    """Decide one target from the database, or return ``None`` to visit it.

    This is the planning half of an Assets decision; a visit makes the half
    that needs the files on disk or a source. *catalog* is ``None`` unless the
    sources the target asks are all catalogs, and then is what they offer it.
    The rules apply in order:

    1. What a slot holds that no source may replace is kept: skipped, or
       visited to download a missing saved selection again.
    2. On a catalog-only run, a target no catalog serves keeps what it holds
       the same way; holding nothing, it is no match, or skipped when
       OvertureDB is disabled: no option would find it anything.
    3. A saved selection on disk that already is the catalog's offer is
       skipped: replacing it would fetch the same art.
    4. A target checked within the Skip recently checked window is skipped,
       unless its saved selection is missing, which a visit downloads again.
    5. Everything else is visited.
    """
    asset = target.asset
    saved = selection(asset)
    # The file is gone, or another program replaced it.
    missing = bool(missing_deliveries(asset))
    if holds(asset) and not params.precedence.replacing:
        reason = kept_reason(saved=saved is not None, said=None)
    elif catalog is not None and catalog.value is None:
        if not holds(asset):
            outcome = JobOutcome.NO_MATCH if catalog.enabled else JobOutcome.SKIPPED
            return outcome, catalog.reason
        reason = kept_reason(saved=saved is not None, said=catalog.reason)
    elif (
        catalog is not None
        and not missing
        and saved is not None
        and catalog.value == (saved.url or saved.youtube_id)
    ):
        reason = f"saved selection is already the {catalog.label}"
    elif checked_recently(target.last_checked, params):
        reason = f"checked within the last {recent_window_label(params)}"
    else:
        return None
    return None if saved is not None and missing else (JobOutcome.SKIPPED, reason)


def recent_window_label(params: RunParams) -> str:
    """Name the skip-recent window the way the user set it."""
    return count_label(
        params.skip_recent_val, params.skip_recent_unit.value.removesuffix("s")
    )


def checked_recently(last_checked: datetime | None, params: RunParams) -> bool:
    """Return whether *last_checked* falls inside the skip-recent window."""
    if params.skip_recent_val <= 0 or last_checked is None:
        return False
    window = timedelta(seconds=params.skip_recent_val * params.skip_recent_unit.seconds)
    return utc_now() - last_checked < window


def kinds(params: RunParams) -> list[ServerAsset]:
    """The asset kinds a run decides on, in the order results are listed."""
    if isinstance(params, ThemeRunRequest):
        return [ServerAsset.THEME]
    wanted = {art_type.server_asset for art_type in params.art_types}
    return [kind for kind in ServerAsset if kind in wanted]


@dataclass(frozen=True, slots=True)
class Unusable:
    """A source of the run that cannot serve a target, and why."""

    reason: str


def triage(target: Target, sources: Sequence[RunSource]) -> list[RunSource | Unusable]:
    """*sources* in order: each that can serve *target*, or why it cannot.

    Local art matching compares a collection's art with the image in place,
    Mediux finds a collection by its TMDB ID, and YouTube search looks for
    titles only.
    """
    entries: list[RunSource | Unusable] = []
    row = target.collection
    for source in sources:
        if row is not None and source is ThemeRunSource.YOUTUBE_SEARCH:
            continue
        reason = unservable(row, target.kind, source) if row is not None else None
        entries.append(source if reason is None else Unusable(reason))
    if row is not None and target.kind is ServerAsset.THEME and not entries:
        entries.append(Unusable(CATALOG_THEMES_ONLY))
    elif not sources:
        entries.append(Unusable(NO_SOURCES))
    return entries


def usable(entries: Sequence[RunSource | Unusable]) -> list[RunSource]:
    """The sources among *entries* that can serve their target."""
    return [entry for entry in entries if not isinstance(entry, Unusable)]


def unservable(
    row: MediaCollection, kind: ServerAsset, source: RunSource
) -> str | None:
    """Why *source* cannot serve a collection's art, if it cannot."""
    if source not in {ArtRunSource.LOCAL_ART_MATCHING, ArtRunSource.MEDIUX}:
        return None
    if row.tmdb_collection_id is None:
        return f"{source.label}: the collection has no TMDB collection ID"
    if source is ArtRunSource.MEDIUX:
        return None
    asset = read_asset(row, kind)
    if asset.content_hash is None and not any(
        seen.observed_ref for seen in asset.deliveries
    ):
        return "Local art matching: the collection has no image to compare"
    return None


def planning_pick(
    target: Target,
    sources: Sequence[RunSource],
    index: CatalogIndex | None,
) -> CatalogPick | None:
    """What decides *target* while planning: what the catalogs among *sources* offer.

    ``None`` leaves a target some source other than a catalog can try to its
    visit. A target no usable source can serve is decided as no match.
    """
    entries = triage(target, sources)
    serving = usable(entries)
    if not serving:
        reasons = tuple(
            entry.reason for entry in entries if isinstance(entry, Unusable)
        )
        return CatalogPick(None, notes=reasons, enabled=True)
    if index is None or not all(source.catalog for source in serving):
        return None
    pick = catalog_pick(target, serving, index)
    if pick.value is not None:
        return pick
    # Each source's notes stand where it does in the run's order.
    notes: list[str] = []
    for entry in entries:
        if isinstance(entry, Unusable):
            notes.append(entry.reason)
        elif entry is serving[0]:
            notes.extend(pick.notes)
    return CatalogPick(
        None,
        notes=tuple(notes),
        enabled=pick.enabled or len(serving) < len(entries),
    )


def not_needed(target: Target, index: CatalogIndex) -> str | None:
    """Why nothing is needed for *target*, when nothing is.

    What is needed is recorded on the asset; the reason only names its cause.
    """
    if target.asset.needed:
        return None
    if (row := target.collection) is None:
        return NO_THEME
    if target.kind is not ServerAsset.THEME:
        return f"collection settings need no {target.kind.value}"
    entry = index.collections.get(row.tmdb_collection_id or 0)
    return NO_THEME if entry and entry.get("no_theme") else THEME_NOT_NEEDED


@dataclass(frozen=True, slots=True)
class Batch:
    """A page of planned visits: titles or collections, by ID."""

    collections: bool
    visits: dict[int, tuple[Slot, ...]]


@dataclass(slots=True, frozen=True)
class AssetPlan:
    """Every target of one run: decided while planning, or to visit.

    Visits hold IDs rather than rows, so a plan for the whole library stays
    small; each batch's rows are loaded, and its files read, when visited.
    """

    #: Decided targets by whether they are a collection's, outcome and reason.
    decided: Counter[tuple[bool, JobOutcome, str]] = field(
        default_factory=Counter[tuple[bool, JobOutcome, str]]
    )
    #: How many movies, shows and collections the run visits.
    visited: Counter[CatalogMediaType] = field(
        default_factory=Counter[CatalogMediaType]
    )
    _titles: list[tuple[MediaSortKey, int, tuple[Slot, ...]]] = field(
        default_factory=list[tuple[MediaSortKey, int, tuple[Slot, ...]]]
    )
    _collections: list[tuple[MediaSortKey, int, tuple[Slot, ...]]] = field(
        default_factory=list[tuple[MediaSortKey, int, tuple[Slot, ...]]]
    )

    def decide(self, target: Target, outcome: PlannedOutcome) -> None:
        """Count one target decided while planning."""
        self.decided[target.collection is not None, *outcome] += 1

    def visit(self, owner: MediaItem | MediaCollection, slots: list[Slot]) -> None:
        """Keep *owner*'s *slots* for a visit, in the order they are given."""
        if not slots:
            return
        owner_id = stored_id(owner)
        if isinstance(owner, MediaCollection):
            key = media_sort_key(owner.media_types[0], owner.title, owner_id)
            self._collections.append((key, owner_id, tuple(slots)))
            self.visited[CatalogMediaType.COLLECTION] += 1
        else:
            key = media_sort_key(owner.media_type, owner.title, owner.id)
            self._titles.append((key, owner_id, tuple(slots)))
            self.visited[CatalogMediaType(owner.media_type)] += 1

    @property
    def total(self) -> int:
        """How many targets the run reports on, decided or visited."""
        visits = (*self._titles, *self._collections)
        return self.decided.total() + sum(len(slots) for _, _, slots in visits)

    def batches(self) -> Iterator[Batch]:
        """Yield the visits a page at a time: titles, then collections, by title."""
        for collections, visits in ((False, self._titles), (True, self._collections)):
            for page in batched(sorted(visits), PAGE_SIZE, strict=False):
                yield Batch(collections, {owner: slots for _, owner, slots in page})


def slot(target: Target) -> Slot:
    """Return the slot *target* fills: its kind, and its season if any."""
    return target.kind, target.owner.id if isinstance(target.owner, Season) else None


def _plan_targets(
    plan: AssetPlan,
    targets: list[Target],
    params: RunParams,
    index: CatalogIndex,
    *,
    catalog: bool,
    refused: str | None = None,
) -> None:
    """Decide what the database alone settles of *targets*; keep the rest.

    *catalog* says a target whose usable sources are all catalogs is decided
    here, and *refused* is why none can be filled, when none can.
    """
    visits: dict[int, tuple[MediaItem | MediaCollection, list[Slot]]] = {}
    for target in targets:
        owner = target.collection or target.title
        visits.setdefault(stored_id(owner), (owner, []))
        if reason := not_needed(target, index) or refused:
            plan.decide(target, (JobOutcome.SKIPPED, reason))
            continue
        sources = params.precedence.asked(holding=holds(target.asset))
        decided = planned_outcome(
            params,
            target,
            planning_pick(target, sources, index if catalog else None),
        )
        if decided is None:
            visits[stored_id(owner)][1].append(slot(target))
        else:
            plan.decide(target, decided)
    for owner, slots in visits.values():
        plan.visit(owner, slots)


async def read_titles(
    session: AsyncSession,
    items: Sequence[MediaItem],
    params: RunParams,
    *,
    catalog: bool,
) -> tuple[list[Target], CatalogIndex]:
    """Return every target of *items* and, with *catalog*, their catalog entries."""
    wanted = kinds(params)
    seasons = (
        await SeasonRepository(session).of_items(
            [stored_id(item) for item in items if item.media_type is MediaType.SHOW],
            tracked=True,
        )
        if ServerAsset.SEASON_POSTER in wanted
        else []
    )
    index = (
        await CatalogIndex.build(session, items) if catalog else CatalogIndex.empty()
    )
    return title_targets(items, seasons, wanted), index


async def read_collections(
    session: AsyncSession, rows: Sequence[MediaCollection], params: RunParams
) -> tuple[list[Target], CatalogIndex]:
    """Return every target of *rows*, and their catalog entries."""
    index = await CatalogIndex.build_collections(session, rows)
    return collection_targets(rows, kinds(params)), index


async def collections_in_scope(
    params: RunParams, *, database: Database
) -> AsyncIterator[list[MediaCollection]]:
    """Yield the collections a run covers a page at a time, between sessions."""
    after = 0
    while True:
        async with database.read_session() as session:
            rows = await CollectionRepository(session).run_targets(
                after=after,
                collection_ids=params.collection_ids,
                collection_groups=params.collection_groups,
                include_unmonitored=params.include_unmonitored,
            )
        if not rows:
            return
        yield rows
        after = stored_id(rows[-1])


async def plan_run(
    params: RunParams,
    *,
    database: Database,
    read: Callable[[int], Awaitable[None]] | None = None,
    themes_unavailable: str | None = None,
) -> AssetPlan:
    """Plan every target in scope without reading a file or asking a source.

    Args:
        params: The run's request.
        database: Where its scope is read.
        read: Told how many targets each chunk planned, as it is planned.
        themes_unavailable: Why no collection theme can be written, when none can.
    """
    plan = AssetPlan()
    reported = 0

    async def report() -> None:
        nonlocal reported
        if read is not None:
            await read(plan.total - reported)
        reported = plan.total

    # Catalog picks decide a target only when every usable source is a catalog.
    catalog = params.precedence.catalogs_only
    after_id = 0
    titles = not params.collection_scope or bool(params.library_ids)
    while titles:
        # Read a chunk by ID in one session, and plan it after the session
        # closes, so the read lock is never held while a report awaits.
        async with database.read_session() as session:
            items = await MediaItemRepository(session).list_run_targets(
                params.library_ids,
                item_ids=params.item_ids,
                include_unmonitored=params.include_unmonitored,
                after_id=after_id,
                limit=CHUNK_SIZE,
            )
            targets, index = await read_titles(session, items, params, catalog=catalog)
        _plan_targets(plan, targets, params, index, catalog=catalog)
        await report()
        titles = len(items) == CHUNK_SIZE
        after_id = max((stored_id(item) for item in items), default=0)
    if params.collection_scope:
        async for rows in collections_in_scope(params, database=database):
            async with database.read_session() as session:
                targets, index = await read_collections(session, rows, params)
            # A collection's sources are catalogs, unless local art matching
            # can compare its image; planning asks which apply to each.
            _plan_targets(
                plan, targets, params, index, catalog=True, refused=themes_unavailable
            )
            await report()
    return plan
