"""Artwork candidates for one slot, from every source that offers art.

The source picker and the matcher both read candidates through here, so they
offer and compare the same images under the same settings.
"""

lazy import asyncio
lazy import logging
lazy from collections.abc import Coroutine, Iterable, Mapping, Sequence
lazy from dataclasses import dataclass, field
lazy from operator import attrgetter
lazy from typing import Any, Self

lazy from overture.catalog_contract.contract import art_source
lazy from overture.config import Settings
lazy from overture.db.models.catalog import CatalogCollection
lazy from overture.db.models.media_collection import MediaCollection
lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.models.settings import AppSettings, get_app_settings
lazy from overture.db.session import Database
lazy from overture.domain import (
    ArtLanguageFilter,
    ArtSource,
    ArtType,
    AspectRatioTolerance,
    CatalogMediaType,
    CollectionPosterStyle,
    MediaType,
)
lazy from overture.integrations.mediux import MediuxClient, MediuxTitle
lazy from overture.integrations.tmdb import TMDBClient
lazy from overture.media_servers.registry import Provider, ProviderRegistry
lazy from overture.repositories.catalog import CatalogRepository
lazy from overture.schemas.art import ArtCandidate
lazy from overture.schemas.criteria import FilterGroup, TmdbPersonSource
lazy from overture.services.catalog.entries import (
    COLLECTION_POSTER_FIELD,
    catalog_collection_entry,
)
lazy from overture.services.catalog.lookup import build_candidate, get_art_candidates
lazy from overture.services.collection_policy.effective import resolve_policy
lazy from overture.services.schedules.store import catalog_enabled
lazy from overture.services.servers.identity import resolve_art_owners
lazy from overture.utils.failures import Failure, attempt
lazy from overture.utils.image import is_valid_aspect_ratio
lazy from overture.utils.image_fetch import is_valid_image_format

logger = logging.getLogger(__name__)


#: The source that offers a collection its members' backgrounds.
MEMBER_BACKGROUNDS = "Members"
#: Backgrounds each member offers its collection, the largest.
MEMBER_BACKGROUNDS_EACH = 10
#: Members' backgrounds a collection is offered at most, the largest. As
#: many members are read, since more could offer none of their own.
MEMBER_BACKGROUNDS_TOTAL = 100


@dataclass(slots=True, frozen=True)
class CandidatePolicy:
    """The settings that decide which candidates are offered."""

    art_language_filter: ArtLanguageFilter
    aspect_ratio_tolerance: AspectRatioTolerance
    disable_media_server_art: bool
    skip_media_server_tmdb_urls: bool
    mediux_art: bool

    @classmethod
    def of(cls, settings: AppSettings) -> Self:
        """Return the policy the saved settings describe."""
        return cls(
            art_language_filter=settings.art_language_filter,
            aspect_ratio_tolerance=settings.aspect_ratio_tolerance,
            disable_media_server_art=settings.disable_media_server_art,
            skip_media_server_tmdb_urls=settings.skip_media_server_tmdb_urls,
            mediux_art=settings.mediux_art,
        )

    def accepts(self, candidate: ArtCandidate, art_type: ArtType) -> bool:
        """Return whether a provider image has a usable format and shape."""
        return is_valid_image_format(candidate.url) and is_valid_aspect_ratio(
            candidate.width or 0,
            candidate.height or 0,
            art_type,
            self.aspect_ratio_tolerance,
        )

    def usable(
        self, candidates: Iterable[ArtCandidate], art_type: ArtType
    ) -> list[ArtCandidate]:
        """Return those of *candidates* it accepts, in their order."""
        return [each for each in candidates if self.accepts(each, art_type)]


@dataclass(slots=True, frozen=True)
class CandidateSources:
    """Candidates by the source that offered them, and the sources that failed."""

    by_source: dict[str, list[ArtCandidate]] = field(
        default_factory=dict[str, list[ArtCandidate]]
    )
    errors: list[str] = field(default_factory=list[str])

    def flat(self) -> list[ArtCandidate]:
        """Return every candidate once, the first source offering a URL keeping it.

        Sources are in :func:`in_source_order`, so TMDB's art sorts higher when
        match scores tie.
        """
        unique: dict[str, ArtCandidate] = {}
        for candidates in self.by_source.values():
            for candidate in candidates:
                unique.setdefault(candidate.url, candidate)
        return list(unique.values())


def in_source_order(
    by_source: dict[str, list[ArtCandidate]],
) -> dict[str, list[ArtCandidate]]:
    """*by_source* as the art panel lists it.

    TMDB, media servers and members, Mediux, OvertureDB, then generated art.

    TMDB, Mediux and OvertureDB each keep everything they offer, even when
    OvertureDB chose an image of another; media servers and members drop any
    image those or an earlier server already offer.
    """
    own = {ArtSource.TMDB, ArtSource.MEDIUX, ArtSource.OVERTUREDB}
    held = {c.url for name in own for c in by_source.get(name, ())}
    unique: dict[str, list[ArtCandidate]] = {}
    for name, candidates in by_source.items():
        if name in own:
            unique[name] = list({c.url: c for c in candidates}.values())
        else:
            unique[name] = [c for c in candidates if c.url not in held]
            held.update(c.url for c in unique[name])
    rank: dict[str, int] = {
        ArtSource.TMDB: 0,
        ArtSource.MEDIUX: 2,
        ArtSource.OVERTUREDB: 3,
        ArtSource.GENERATED: 4,
    }
    return dict(sorted(unique.items(), key=lambda pair: rank.get(pair[0], 1)))


def mediux_title(owner: MediaItem | MediaCollection) -> MediuxTitle:
    """Return how Mediux is asked about a title or a collection."""
    if isinstance(owner, MediaCollection):
        return MediuxTitle(
            CatalogMediaType.COLLECTION,
            owner.title,
            year=None,
            tmdb_id=owner.tmdb_collection_id,
        )
    return MediuxTitle(
        CatalogMediaType(owner.media_type),
        owner.title,
        year=owner.year,
        tmdb_id=owner.tmdb_id,
        imdb_id=owner.imdb_id,
        tvdb_id=owner.tvdb_id,
    )


class ArtCandidates:
    """Read one slot's artwork options from every source, concurrently."""

    def __init__(
        self,
        *,
        database: Database,
        provider_registry: ProviderRegistry,
        tmdb_client: TMDBClient,
        mediux: MediuxClient,
        app_config: Settings,
    ) -> None:
        self._database = database
        self._providers = provider_registry
        self._tmdb = tmdb_client
        self._mediux = mediux
        self._app_config = app_config

    async def gather(
        self,
        item: MediaItem,
        art_type: ArtType,
        *,
        season_id: int | None,
        season_num: int | None,
        policy: CandidatePolicy,
        include_overturedb: bool = True,
        ranked: bool = True,
    ) -> CandidateSources:
        """Return the slot's candidates; a failing source is reported and skipped.

        A season poster names its season by ID for the media server and by
        number for the others. The media server is asked only about stored
        items, which it can hold. *ranked* lists each source's best art first,
        which a caller that compares every candidate has no use for.
        """
        lookups: dict[str, Coroutine[Any, Any, list[ArtCandidate]]] = {}
        if self._app_config.tmdb_configured and item.tmdb_id:
            lookups[ArtSource.TMDB] = self._tmdb_candidates(
                item, art_type, season_num, policy
            )
        if policy.mediux_art:
            lookups[ArtSource.MEDIUX] = self.mediux_art(
                mediux_title(item), art_type, season_num, policy, ranked=ranked
            )
        if include_overturedb:
            lookups[ArtSource.OVERTUREDB] = self._overturedb_candidates(
                item, art_type, season_num
            )
        if item.id is not None and not policy.disable_media_server_art:
            for owner in await resolve_art_owners(
                item.id,
                art_type,
                season_id,
                database=self._database,
                provider_registry=self._providers,
            ):
                lookups[owner.provider.server.title] = self._server_art(
                    owner.provider, owner.server_item_id, art_type, policy
                )
        return await _resolve(item.title, lookups)

    async def _tmdb_candidates(
        self,
        item: MediaItem,
        art_type: ArtType,
        season_num: int | None,
        policy: CandidatePolicy,
    ) -> list[ArtCandidate]:
        if item.tmdb_id is None or (art_type.owned_by_season and season_num is None):
            return []
        candidates = await self._tmdb.art_candidates(
            item.media_type,
            item.tmdb_id,
            art_type,
            season_num=season_num,
            language_filter=policy.art_language_filter,
        )
        return policy.usable(candidates, art_type)

    async def expect(
        self, titles: Mapping[CatalogMediaType, int], policy: CandidatePolicy
    ) -> None:
        """Ready the sources for a run over many *titles*.

        Mediux says once which titles it has art for. Without that each title
        is asked about, so a failed read only costs time.
        """
        if not policy.mediux_art:
            return
        for family, count in titles.items():
            await attempt(
                f"Reading Mediux's {family} index",
                self._mediux.load_index(family, count),
            )

    async def mediux_art(
        self,
        title: MediuxTitle,
        art_type: ArtType,
        season_num: int | None,
        policy: CandidatePolicy,
        *,
        ranked: bool = True,
    ) -> list[ArtCandidate]:
        """Return Mediux's art for a slot, the most downloaded Sets' first."""
        candidates = await self._mediux.art_candidates(
            title,
            art_type,
            season_num=season_num,
            language_filter=policy.art_language_filter,
            ranked=ranked,
        )
        return policy.usable(candidates, art_type)

    async def from_a_set_of(
        self, links: Iterable[str], offered: Sequence[ArtCandidate]
    ) -> ArtCandidate | None:
        """Return which of *offered* shares a show's Mediux Set with one of *links*.

        The first link whose Set has one decides.
        """
        seen: set[str] = set()
        for link in links:
            if link in seen:
                continue
            held = await self._mediux.show_set_links(link)
            if art := next((art for art in offered if art.url in held), None):
                return art
            seen |= held
        return None

    @staticmethod
    async def _server_art(
        provider: Provider,
        server_item_id: str,
        art_type: ArtType,
        policy: CandidatePolicy,
    ) -> list[ArtCandidate]:
        candidates = await provider.get_art_candidates(server_item_id, art_type)
        accepted = [
            candidate
            for candidate in policy.usable(candidates, art_type)
            if not (
                policy.skip_media_server_tmdb_urls
                and art_source(candidate.url) == ArtSource.TMDB
            )
        ]
        accepted.sort(key=attrgetter("area"), reverse=True)
        return accepted

    async def _overturedb_candidates(
        self, item: MediaItem, art_type: ArtType, season_num: int | None
    ) -> list[ArtCandidate]:
        """Return the catalog's curated artwork, which is offered as it is."""
        async with self._database.read_session() as session:
            return await get_art_candidates(
                session,
                item,
                art_type,
                season_num,
            )

    async def gather_collection(
        self, collection: MediaCollection, art_type: ArtType, policy: CandidatePolicy
    ) -> CandidateSources:
        """Use the same source policy, ordering and error handling for collections.

        OvertureDB offers each of its posters, marked with its style, the
        collection's own first.
        """
        person = (
            self._collection_person(collection)
            if collection.tmdb_collection_id is None and art_type is ArtType.POSTER
            else None
        )
        if collection.tmdb_collection_id is None and person is None:
            return CandidateSources()
        entry, posters = await self._collection_entry(collection)
        lookups: dict[str, Coroutine[Any, Any, list[ArtCandidate]]] = {}
        if collection.tmdb_collection_id:
            lookups = self._franchise_lookups(
                mediux_title(collection),
                collection.tmdb_collection_id,
                art_type,
                policy,
            )
        elif self._app_config.tmdb_configured and person is not None:
            lookups[ArtSource.TMDB] = self._person_tmdb(person, policy)
        if not policy.disable_media_server_art:
            # A server's first copy stands for its copies in other libraries.
            for part in collection.copies:
                if not self._providers.configured_server_id(part.server_id):
                    continue
                provider = self._providers.get(part.server_id)
                if provider.server.title not in lookups:
                    lookups[provider.server.title] = self._server_art(
                        provider, part.copy_id, art_type, policy
                    )
        found = await _resolve(collection.title, lookups)
        catalog = _catalog_collection_candidates(entry, art_type, posters)
        styles = {c.url: c.poster_style for c in catalog if c.poster_style}
        by_source = (
            {
                name: [
                    c.model_copy(update={"poster_style": styles[c.url]})
                    if c.url in styles
                    else c
                    for c in candidates
                ]
                for name, candidates in found.by_source.items()
            }
            if styles
            else found.by_source
        )
        return CandidateSources(
            in_source_order({ArtSource.OVERTUREDB: catalog, **by_source}),
            found.errors,
        )

    async def gather_franchise(
        self, tmdb_id: int, art_type: ArtType, policy: CandidatePolicy
    ) -> CandidateSources:
        """Return the art of a TMDB collection Overture holds nothing of."""
        title = MediuxTitle(
            CatalogMediaType.COLLECTION, name="", year=None, tmdb_id=tmdb_id
        )
        return await _resolve(
            f"TMDB collection {tmdb_id}",
            self._franchise_lookups(title, tmdb_id, art_type, policy),
        )

    def _franchise_lookups(
        self,
        title: MediuxTitle,
        tmdb_id: int,
        art_type: ArtType,
        policy: CandidatePolicy,
    ) -> dict[str, Coroutine[Any, Any, list[ArtCandidate]]]:
        """The services that know a TMDB collection by its ID."""
        lookups: dict[str, Coroutine[Any, Any, list[ArtCandidate]]] = {}
        if self._app_config.tmdb_configured:
            lookups[ArtSource.TMDB] = self._collection_tmdb(tmdb_id, art_type, policy)
        if policy.mediux_art:
            lookups[ArtSource.MEDIUX] = self.mediux_art(title, art_type, None, policy)
        return lookups

    async def member_backgrounds(
        self,
        title: str,
        members: Sequence[tuple[MediaType, int]],
        policy: CandidatePolicy,
    ) -> list[ArtCandidate]:
        """Return the members' TMDB backgrounds for their collection, largest first.

        Each member offers its :data:`MEMBER_BACKGROUNDS_EACH` largest, and
        the :data:`MEMBER_BACKGROUNDS_TOTAL` largest of those are kept. A
        member TMDB cannot answer for offers none.
        """
        if not self._app_config.tmdb_configured or not members:
            return []
        results = await asyncio.gather(
            *(
                attempt(
                    f"Reading the backgrounds of TMDB {media_type} {tmdb_id}",
                    self._tmdb.art_candidates(
                        media_type,
                        tmdb_id,
                        ArtType.BACKGROUND,
                        language_filter=policy.art_language_filter,
                    ),
                )
                for media_type, tmdb_id in members
            )
        )
        offered: dict[str, ArtCandidate] = {}
        failed = 0
        for result in results:
            if isinstance(result, Failure):
                failed += 1
                continue
            accepted = policy.usable(result, ArtType.BACKGROUND)
            for candidate in sorted(accepted, key=attrgetter("area"), reverse=True)[
                :MEMBER_BACKGROUNDS_EACH
            ]:
                offered.setdefault(candidate.url, candidate)
        if failed:
            logger.warning("Backgrounds of %s members of %s failed", failed, title)
        return sorted(offered.values(), key=attrgetter("area"), reverse=True)[
            :MEMBER_BACKGROUNDS_TOTAL
        ]

    @staticmethod
    def _collection_person(collection: MediaCollection) -> int | None:
        """The TMDB person whose credits a collection's criteria list first."""
        return next(
            (
                condition.source.person_id
                for part in collection.libraries
                if part.criteria is not None
                for condition in FilterGroup.model_validate(
                    part.criteria
                ).source_conditions()
                if isinstance(condition.source, TmdbPersonSource)
            ),
            None,
        )

    async def _person_tmdb(
        self, person_id: int, policy: CandidatePolicy
    ) -> list[ArtCandidate]:
        return policy.usable(
            await self._tmdb.person_portraits(person_id), ArtType.POSTER
        )

    async def _collection_tmdb(
        self, tmdb_id: int, art_type: ArtType, policy: CandidatePolicy
    ) -> list[ArtCandidate]:
        candidates = await self._tmdb.art_candidates(
            CatalogMediaType.COLLECTION,
            tmdb_id,
            art_type,
            language_filter=policy.art_language_filter,
        )
        return policy.usable(candidates, art_type)

    async def _collection_entry(
        self, collection: MediaCollection
    ) -> tuple[CatalogCollection | None, tuple[CollectionPosterStyle, ...]]:
        """OvertureDB's entry for the collection, if enabled, and its poster styles."""
        async with self._database.read_session() as session:
            posters = resolve_policy(
                await get_app_settings(session), collection.group, collection.rule
            ).overturedb_posters
            if not collection.tmdb_collection_id or not await catalog_enabled(session):
                return None, posters
            entries = await CatalogRepository(session).collections_by_tmdb_id(
                {collection.tmdb_collection_id}
            )
        return entries.get(collection.tmdb_collection_id), posters


async def _resolve(
    title: str, lookups: dict[str, Coroutine[Any, Any, list[ArtCandidate]]]
) -> CandidateSources:
    by_source: dict[str, list[ArtCandidate]] = {}
    errors: list[str] = []
    results = await asyncio.gather(
        *(
            attempt(f"{name} artwork lookup for {title}", lookup)
            for name, lookup in lookups.items()
        )
    )
    for name, result in zip(lookups, results, strict=True):
        if isinstance(result, Failure):
            # The source was asked, so it is listed, with nothing to offer.
            by_source[name] = []
            errors.append(f"{name} artwork lookup failed: {result.reason}")
            logger.warning("%s artwork for %s failed: %s", name, title, result.reason)
        else:
            by_source[name] = result
    return CandidateSources(in_source_order(by_source), errors)


def _catalog_collection_candidates(
    entry: CatalogCollection | None,
    art_type: ArtType,
    posters: tuple[CollectionPosterStyle, ...],
) -> list[ArtCandidate]:
    """OvertureDB's art for a collection slot; posters of the styles it takes first.

    The styles *posters* orders come in its order, then the others.
    """
    if entry is None:
        return []
    if art_type is not ArtType.POSTER:
        candidate = build_candidate(entry.background_url, art_type)
        return [candidate] if candidate else []
    held = catalog_collection_entry(entry)
    styles = [
        *posters,
        *(style for style in CollectionPosterStyle if style not in posters),
    ]
    return [
        candidate.model_copy(update={"poster_style": style})
        for style in styles
        if (url := held.get(COLLECTION_POSTER_FIELD[style]))
        and (candidate := build_candidate(url, art_type))
    ]
