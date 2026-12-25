"""What the sources of an Assets run offer one target.

Sources are asked in the run's order until one decides; a target that holds
something asks only those ranked above Current selection (see
:class:`~overture.schemas.asset_runs.SourcePrecedence`). A decision is a link
or video to download, or one to save as the selection of the content already
in place (an adoption). A source without one says why: it declined art that
differs from the local file, it failed, or it had nothing.
"""

lazy from abc import ABC, abstractmethod
lazy from collections.abc import Awaitable, Callable, Mapping, Sequence
lazy from dataclasses import dataclass, field
lazy from functools import partial
lazy from typing import override

lazy from overture.db.ledger import (
    FileFacts,
    art_source,
    local_file,
    read_asset,
    selection,
)
lazy from overture.db.models.media_collection import MediaCollection
lazy from overture.db.models.season import Season
lazy from overture.db.models.settings import get_app_settings
lazy from overture.db.session import Database
lazy from overture.db.stored import stored_id
lazy from overture.domain import (
    MATCH_THRESHOLD_MAX,
    PERFECT_MATCH_ONLY,
    ArtRunSource,
    ArtSource,
    ArtType,
    CatalogMediaType,
    CollectionPosterStyle,
    RunSource,
    ServerAsset,
    ThemeRunSource,
)
lazy from overture.schemas.art import ArtCandidate, ArtMatchResponse
lazy from overture.schemas.asset_runs import ArtRunRequest
lazy from overture.services.art.candidates import (
    ArtCandidates,
    CandidatePolicy,
    mediux_title,
)
lazy from overture.services.art.collection_art import (
    CollectionArtService,
    chosen_poster_style,
)
lazy from overture.services.art.matcher import ArtMatcher
lazy from overture.services.art.perfect_match import (
    accepted_matches,
    accepts,
    comparison_threshold,
)
lazy from overture.services.art.selection import adopt_art
lazy from overture.services.asset_runs.plan import (
    Target,
    Unusable,
    catalog_pick,
    triage,
)
lazy from overture.services.catalog.index import CatalogIndex
lazy from overture.services.downloads.youtube import YouTubeResolver
lazy from overture.services.storage.assets import AssetStorage
lazy from overture.utils.art_urls import PublicArtUrl
lazy from overture.utils.failures import Failure, attempt

#: Why artwork candidates were not compared.
REJECTED_CANDIDATES = "rejected on size or aspect ratio"


def no_match_reason(match_result: ArtMatchResponse, threshold: int) -> str:
    """Say why local art matching found nothing for one slot."""
    if reason := match_result.reason:
        return reason
    rejected = match_result.prefiltered
    if not match_result.total_compared:
        if rejected == 1:
            return f"1 candidate {REJECTED_CANDIDATES}"
        return (
            f"all {rejected} candidates {REJECTED_CANDIDATES}"
            if rejected
            else "no candidates returned by enabled artwork providers"
        )
    within = (
        "no perfect match"
        if threshold == PERFECT_MATCH_ONLY
        else f"nothing within distance {threshold}"
    )
    return f"{within}, {rejected} {REJECTED_CANDIDATES}" if rejected else within


#: What the comparison reference was, as said in a reason.
_REFERENCE_NOTES: frozendict[str, str] = frozendict(
    {
        "media_server": "compared with the media server's image",
        "saved_url": "compared with the saved URL's image",
    }
)

#: What a reason adds when a download replaces the file in a title's folder.
REPLACES_LOCAL_FILE = "; replaces the local file"


@dataclass(frozen=True, slots=True)
class Decision:
    """What a source decided for a target."""

    #: The link, or the YouTube ID of a theme.
    value: str
    reason: str
    #: Saves the link, made public, as the selection of the content in place,
    #: which it was verified identical to; nothing is downloaded. It answers
    #: whether it was saved: not when the content or selection changed since.
    adopt: Callable[[PublicArtUrl], Awaitable[bool]] | None = None
    #: Which OvertureDB poster a collection poster link is.
    poster_style: CollectionPosterStyle | None = None


@dataclass(slots=True, frozen=True)
class Notes:
    """Why the sources that were asked did not decide."""

    errors: list[str] = field(default_factory=list[str])
    declined: list[str] = field(default_factory=list[str])
    empty: list[str] = field(default_factory=list[str])

    def text(self) -> str:
        """Return the notes as one line, declined sources first."""
        return "; ".join([*self.declined, *self.errors, *self.empty])


@dataclass(frozen=True, slots=True)
class BatchFacts:
    """What one batch's sources read once for all its targets."""

    index: CatalogIndex
    #: Which candidates the settings offer.
    policy: CandidatePolicy
    #: How a title's theme is searched for on YouTube.
    search_format: str = "{title} theme"
    #: The shortest and longest theme a download takes, in seconds.
    durations: tuple[int, int] = (0, 3600)
    #: The seasons of each show the batch fills season posters of, by its ID.
    seasons: Mapping[int, Sequence[Season]] = frozendict()


#: Results read per YouTube search, for one a theme download takes.
_SEARCH_RESULTS = 10


def _sized(reason: str, candidate: ArtCandidate) -> str:
    """Add the artwork's size to *reason* when its source reported one."""
    if candidate.width and candidate.height:
        return f"{reason}; {candidate.width}x{candidate.height}"
    return reason


def _replaces(target: Target) -> str:
    """What a download's reason adds when it replaces a title's local file."""
    return REPLACES_LOCAL_FILE if local_file(target.asset) is not None else ""


def _show_links(target: Target, season: Season, seasons: Sequence[Season]) -> list[str]:
    """The Mediux art saved for *season*'s show: the nearest season's first."""
    nearest = sorted(
        seasons,
        key=lambda other: (abs(other.season_num - season.season_num), other.season_num),
    )
    held = [
        *(read_asset(other, ServerAsset.SEASON_POSTER) for other in nearest),
        read_asset(target.title, ServerAsset.POSTER),
        read_asset(target.title, ServerAsset.BACKGROUND),
    ]
    return [
        asset.url
        for asset in held
        if asset.url is not None and art_source(asset) is ArtSource.MEDIUX
    ]


@dataclass(frozen=True, slots=True)
class Answer:
    """What the sources asked about one target said."""

    #: The first source's decision, or ``None`` when none decided.
    decision: Decision | None
    notes: Notes


class Sources(ABC):
    """The sources one run asks."""

    __slots__ = ()

    @abstractmethod
    async def prepare(self, visited: Mapping[CatalogMediaType, int]) -> None:
        """Read once what asking about every title *visited* would read of each."""

    async def ask(
        self, target: Target, facts: BatchFacts, sources: Sequence[RunSource]
    ) -> Answer:
        """Ask those of *sources* that serve *target*, in order, until one decides."""
        notes = Notes()
        for source in triage(target, sources):
            if isinstance(source, Unusable):
                notes.empty.append(source.reason)
                continue
            decision = await attempt(
                f"Asking {source.label} about {target.label}",
                self._offer(source, target, facts, notes),
            )
            if isinstance(decision, Failure):
                notes.errors.append(f"{source.label}: {decision.reason}")
            elif decision is not None:
                return Answer(decision, notes)
        return Answer(None, notes)

    @abstractmethod
    async def _offer(
        self, source: RunSource, target: Target, facts: BatchFacts, notes: Notes
    ) -> Decision | None:
        """Return what *source* decides for *target*, or note why it does not."""


@dataclass(frozen=True, slots=True)
class _InPlace:
    """The art a target has in place."""

    fingerprint: str | None
    #: The hash of its content, if known.
    file_hash: str | None
    #: Saves a link as its selection (see :attr:`Decision.adopt`).
    adopt: Callable[[PublicArtUrl], Awaitable[bool]]


@dataclass(frozen=True, slots=True)
class ArtSources(Sources):
    """The sources of an artwork run."""

    params: ArtRunRequest
    matcher: ArtMatcher
    collection_art: CollectionArtService
    candidates: ArtCandidates
    asset_storage: AssetStorage
    database: Database

    @override
    async def prepare(self, visited: Mapping[CatalogMediaType, int]) -> None:
        if {ArtRunSource.MEDIUX, ArtRunSource.LOCAL_ART_MATCHING}.isdisjoint(
            self.params.precedence.sources
        ):
            return
        async with self.database.read_session() as session:
            policy = CandidatePolicy.of(await get_app_settings(session))
        await self.candidates.expect(visited, policy)

    @override
    async def _offer(
        self, source: RunSource, target: Target, facts: BatchFacts, notes: Notes
    ) -> Decision | None:
        if source is ArtRunSource.LOCAL_ART_MATCHING:
            if target.collection is not None:
                return await self._match_collection(
                    target.collection, target.art_type, notes
                )
            return await self._match_title(target, notes)
        if source is ArtRunSource.MEDIUX:
            return await self._mediux(target, facts, notes)
        pick = catalog_pick(target, (source,), facts.index)
        if pick.value is None:
            notes.empty.extend(pick.notes)
            return None
        return await self._compare(
            source,
            target,
            pick.value,
            pick.label,
            poster_style=facts.index.collection_poster_style(
                target.collection, target.art_type
            )
            if target.collection is not None
            else None,
            notes=notes,
        )

    async def _mediux(
        self, target: Target, facts: BatchFacts, notes: Notes
    ) -> Decision | None:
        """Take the art Mediux has for a slot, if it has any."""
        source = ArtRunSource.MEDIUX
        policy = facts.policy
        if not policy.mediux_art:
            notes.empty.append(f"{source.label}: turned off in Settings")
            return None
        art_type = target.art_type
        offered = await self.candidates.mediux_art(
            mediux_title(target.collection or target.title),
            art_type,
            target.owner.season_num if isinstance(target.owner, Season) else None,
            policy,
        )
        if not offered:
            notes.empty.append(f"{source.label}: no {art_type.label}")
            return None
        best = await self._chosen(target, facts, offered)
        return await self._compare(
            source,
            target,
            best.url,
            _sized(f"{source.label} {art_type.label} by {best.creator}", best),
            poster_style=chosen_poster_style(art_type, best)
            if target.collection is not None
            else None,
            notes=notes,
        )

    async def _chosen(
        self, target: Target, facts: BatchFacts, offered: Sequence[ArtCandidate]
    ) -> ArtCandidate:
        """Return which of the art Mediux *offered* a slot takes.

        Art saved from Mediux before stays while Mediux still has it, so that
        a change in downloads does not replace it at every run. A season
        matches its show: its poster comes from a Set the show has art of.
        Otherwise the most downloaded Set's art is taken.
        """
        saved = target.asset.url
        if art := next((art for art in offered if art.url == saved), None):
            return art
        if isinstance(season := target.owner, Season):
            seasons = facts.seasons.get(season.media_item_id, ())
            links = _show_links(target, season, seasons)
            if art := await self.candidates.from_a_set_of(links, offered):
                return art
        return offered[0]

    async def _adopt_file(
        self, target: Target, verified: FileFacts, url: PublicArtUrl
    ) -> bool:
        """Save *url* as the selection of a title's *verified* local file."""
        return await adopt_art(
            stored_id(target.title),
            target.art_type,
            season_id=target.owner.id if isinstance(target.owner, Season) else None,
            url=url,
            verified=verified,
            planned=selection(target.asset),
            asset_storage=self.asset_storage,
            database=self.database,
        )

    async def _adopt_shown(
        self,
        row: MediaCollection,
        art_type: ArtType,
        poster_style: CollectionPosterStyle | None,
        url: PublicArtUrl,
    ) -> bool:
        """Save *url* as the selection of the art the servers show for *row*."""
        return await self.collection_art.adopt(
            stored_id(row),
            art_type,
            url,
            poster_style,
            planned=selection(read_asset(row, art_type.server_asset)),
        )

    async def _in_place(
        self, target: Target, poster_style: CollectionPosterStyle | None
    ) -> _InPlace | None:
        if (row := target.collection) is not None:
            shown = await self.collection_art.in_place(row, target.art_type)
            adopt = partial(self._adopt_shown, row, target.art_type, poster_style)
            return None if shown is None else _InPlace(*shown, adopt)
        local = local_file(target.asset)
        return (
            None
            if local is None
            else _InPlace(
                local.fingerprint,
                local.file_hash,
                partial(self._adopt_file, target, local),
            )
        )

    async def _compare(
        self,
        source: RunSource,
        target: Target,
        url: str,
        label: str,
        *,
        poster_style: CollectionPosterStyle | None,
        notes: Notes,
    ) -> Decision | None:
        """Take *source*'s art unless it differs from the art in place.

        Ranked above Current selection, a source replaces what is in place
        without comparing it.
        """
        in_place = (
            None
            if self.params.precedence.replaces(source)
            else await self._in_place(target, poster_style)
        )
        if in_place is None:
            return Decision(url, label + _replaces(target), poster_style=poster_style)
        compared = await self.matcher.compare(
            url, fingerprint=in_place.fingerprint, content_hash=in_place.file_hash
        )
        what = "the local file" if target.collection is None else "the server's image"
        if compared.identical:
            return Decision(
                url,
                f"{source.label} artwork is identical to {what}",
                adopt=in_place.adopt,
                poster_style=poster_style,
            )
        if accepts(self.params.threshold, distance=compared.distance, identical=False):
            return Decision(
                url,
                f"d={compared.distance} from {source.label}{_replaces(target)}",
                poster_style=poster_style,
            )
        notes.declined.append(
            f"{source.label} artwork is d={compared.distance} from {what} but "
            "not the same file; a match threshold of "
            f"{compared.distance} or more takes it"
            if compared.distance <= MATCH_THRESHOLD_MAX
            else f"{source.label} artwork is a different picture, d={compared.distance}"
        )
        return None

    async def _match_title(self, target: Target, notes: Notes) -> Decision | None:
        """Compare the art sources' candidates with a title's art."""
        threshold = self.params.threshold
        outcome = await self.matcher.match_item_art(
            item_id=stored_id(target.title),
            art_type=target.art_type,
            threshold=comparison_threshold(threshold),
            season_id=target.owner.id if isinstance(target.owner, Season) else None,
            include_overturedb=False,
            refresh=False,
        )
        result = outcome.response
        errors = list(result.errors)
        if failed := result.failed:
            errors.append(f"could not compare {failed} artwork candidates")
        matches = accepted_matches(result.matches, threshold)
        if not matches:
            if errors:
                notes.errors.append(f"Local art matching: {'; '.join(errors)}")
            else:
                notes.empty.append(
                    f"Local art matching: {no_match_reason(result, threshold)}"
                )
            return None
        best = matches[0]
        source = best.source or "an enabled source"
        incomplete = f"; incomplete comparison: {'; '.join(errors)}" if errors else ""
        local = outcome.local_file
        if best.perfect_match and local is not None:
            return Decision(
                best.url,
                _sized(
                    f"perfect match from {source} is identical to the local file", best
                )
                + incomplete,
                adopt=partial(self._adopt_file, target, local),
            )
        reference = result.reference
        detail = (
            REPLACES_LOCAL_FILE.removeprefix("; ")
            if reference == "local_file"
            else _REFERENCE_NOTES.get(reference or "", "")
        )
        reason = _sized(f"d={best.hamming} from {source}", best)
        return Decision(
            best.url, reason + (f"; {detail}" if detail else "") + incomplete
        )

    async def _match_collection(
        self, row: MediaCollection, art_type: ArtType, notes: Notes
    ) -> Decision | None:
        """Compare collection art with the image in place, and adopt a match."""
        threshold = self.params.threshold
        result = await self.collection_art.match(
            stored_id(row), art_type, comparison_threshold(threshold)
        )
        matches = accepted_matches(result.matches, threshold)
        if not matches:
            notes.empty.append(
                f"Local art matching: {no_match_reason(result, threshold)}"
            )
            return None
        best = matches[0]
        poster_style = chosen_poster_style(art_type, best)
        return Decision(
            best.url,
            "matches the server's image",
            adopt=partial(self._adopt_shown, row, art_type, poster_style),
            poster_style=poster_style,
        )


@dataclass(frozen=True, slots=True)
class ThemeSources(Sources):
    """The sources of a theme run."""

    youtube_resolver: YouTubeResolver

    @override
    async def prepare(self, visited: Mapping[CatalogMediaType, int]) -> None:
        """Nothing: the catalogs are read with each batch."""

    @override
    async def _offer(
        self, source: RunSource, target: Target, facts: BatchFacts, notes: Notes
    ) -> Decision | None:
        if source is ThemeRunSource.YOUTUBE_SEARCH:
            return await self._search(target, facts, notes)
        pick = catalog_pick(target, (source,), facts.index)
        if pick.value is None:
            notes.empty.extend(pick.notes)
            return None
        return Decision(pick.value, pick.label + _replaces(target))

    async def _search(
        self, target: Target, facts: BatchFacts, notes: Notes
    ) -> Decision | None:
        """Take YouTube's top result a theme download takes for a title's theme."""
        title = target.title
        name = ThemeRunSource.YOUTUBE_SEARCH.label
        query = (
            facts.search_format.replace("{title}", title.title)
            .replace("{year}", str(title.year) if title.year else "")
            .strip()
        )
        results = await self.youtube_resolver.search(query, limit=_SEARCH_RESULTS)
        shortest, longest = facts.durations
        best = next(
            (
                result
                for result in results
                if result.id and shortest <= (result.duration or 0) <= longest
            ),
            None,
        )
        if best is None:
            within = f" from {shortest}s to {longest}s long" if results else ""
            notes.empty.append(f"{name}: no result{within} for {query!r}")
            return None
        found = best.title
        return Decision(
            best.id, (f"{name}: {found}" if found else name) + _replaces(target)
        )
