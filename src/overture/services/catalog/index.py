"""OvertureDB resolution for a batch of media items, done once."""

lazy from collections.abc import Iterable, Mapping, Sequence
lazy from dataclasses import dataclass, field
lazy from typing import Self

lazy from sqlmodel.ext.asyncio.session import AsyncSession

lazy from overture.db.models.catalog import CatalogCollection, CatalogItem
lazy from overture.db.models.media_collection import MediaCollection
lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.models.season import Season
lazy from overture.db.models.settings import get_app_settings
lazy from overture.domain import ArtType, CollectionPosterStyle, ThemeRunSource
lazy from overture.repositories.catalog import CatalogRepository
lazy from overture.services.catalog.entries import CatalogArt, catalog_collection_poster
lazy from overture.services.collections.policy import resolve_policy
lazy from overture.services.schedule_store import catalog_enabled


def catalog_art_url(
    public_item: CatalogItem,
    season_posters: Mapping[int, str],
    art_type: ArtType,
    season_num: int | None,
) -> str | None:
    """Return the entry's URL for one art slot; *season_posters* by number."""
    if art_type is ArtType.POSTER:
        return public_item.poster_url
    if art_type is ArtType.BACKGROUND:
        return public_item.background_url
    if art_type is ArtType.SEASON_POSTER and season_num is not None:
        return season_posters.get(season_num)
    return None


def catalog_collection_art(
    entry: CatalogCollection,
    art_type: ArtType,
    posters: Sequence[CollectionPosterStyle],
) -> CatalogArt | None:
    """Return a collection entry's artwork for an art slot, if it holds one.

    The poster is the first of the styles *posters* orders that the entry holds.
    """
    if art_type is ArtType.POSTER:
        return catalog_collection_poster(entry, posters)
    if art_type is ArtType.BACKGROUND and entry.background_url:
        return CatalogArt(entry.background_url, None)
    return None


@dataclass(frozen=True, slots=True)
class CatalogPick:
    """What the catalogs offer one target, or why none of them offers anything.

    The Assets planner and the visit that follows it both read a target's catalog
    answer from here, so a target is decided and explained the same way at
    either stage.
    """

    #: The artwork URL or YouTube ID the catalogs offer, if any.
    value: str | None
    #: What *value* is, as named in a log line ("OvertureDB artwork").
    label: str = ""
    #: Why each catalog asked had nothing, in the order they were asked.
    notes: tuple[str, ...] = ()
    #: False when OvertureDB is disabled, so no catalog was read at all.
    enabled: bool = True

    @property
    def reason(self) -> str:
        """Why no catalog offers anything, one clause per catalog."""
        return "; ".join(self.notes)


#: Why a theme run leaves a title OvertureDB flags as having no theme.
NO_THEME = "OvertureDB: this title has no theme"

#: Why a theme run leaves a collection whose settings need no theme.
THEME_NOT_NEEDED = "its collection settings need no theme"

#: Why OvertureDB offers nothing while the user has it switched off.
CATALOG_DISABLED = "OvertureDB is disabled"


@dataclass(frozen=True, slots=True)
class CatalogIndex:
    """What OvertureDB holds for a known set of local media items.

    :func:`build` resolves a batch in two queries; each per-target artwork
    lookup then reads this index without further database access.

    An index built while the catalog is disabled is empty, so a caller that
    asks it questions gets the same answer as one that checked the schedule
    first: nothing on offer.
    """

    items: dict[int, CatalogItem]
    season_posters: dict[int, dict[int, str]]
    #: Whether OvertureDB is enabled; a disabled index holds nothing.
    enabled: bool = True
    collections: dict[int, CatalogCollection] = field(
        default_factory=dict[int, CatalogCollection]
    )
    #: The OvertureDB poster styles each collection takes, by collection ID.
    collection_posters: dict[int, tuple[CollectionPosterStyle, ...]] = field(
        default_factory=dict[int, tuple[CollectionPosterStyle, ...]]
    )

    @classmethod
    async def build_collections(
        cls,
        session: AsyncSession,
        collections: Sequence[MediaCollection],
    ) -> Self:
        """Resolve catalog themes for a bounded batch of collections."""
        if not await catalog_enabled(session):
            return cls.empty(enabled=False)
        entries = await CatalogRepository(session).collections_by_tmdb_id(
            {
                row.tmdb_collection_id
                for row in collections
                if row.tmdb_collection_id is not None
            }
        )
        settings = await get_app_settings(session)
        policies = {
            row.id: resolve_policy(settings, row.group, row.rule)
            for row in collections
            if row.id is not None
        }
        return cls(
            {},
            {},
            collections=entries,
            collection_posters={
                row_id: policy.overturedb_posters for row_id, policy in policies.items()
            },
        )

    @classmethod
    def empty(cls, *, enabled: bool = True) -> Self:
        """Return an index that holds nothing, for disabled or skipped runs."""
        return cls({}, {}, enabled)

    @classmethod
    async def build(cls, session: AsyncSession, items: Sequence[MediaItem]) -> Self:
        """Resolve the catalog's rows for *items*, or nothing when disabled."""
        enabled = await catalog_enabled(session)
        if not enabled or not items:
            return cls.empty(enabled=enabled)

        repository = CatalogRepository(session)
        matched = {
            item.id: public_item
            for item, public_item in zip(
                items, await repository.own_items(items), strict=True
            )
            if item.id is not None and public_item is not None
        }
        season_posters = await repository.season_posters_by_item_ids(
            {
                public_item.id
                for public_item in matched.values()
                if public_item.id is not None
            }
        )
        return cls(
            matched,
            season_posters,
        )

    def art_url(
        self,
        item: MediaItem,
        art_type: ArtType,
        *,
        season: Season | None = None,
    ) -> str | None:
        """Return the catalog's URL for one art slot, if it has one."""
        public_item = self.items.get(item.id) if item.id is not None else None
        if public_item is None or public_item.id is None:
            return None
        return catalog_art_url(
            public_item,
            self.season_posters.get(public_item.id, {}),
            art_type,
            season.season_num if season else None,
        )

    def art(
        self, item: MediaItem, art_type: ArtType, *, season: Season | None = None
    ) -> CatalogPick:
        """Return OvertureDB's artwork for one slot, or why it has none."""
        if url := self.art_url(item, art_type, season=season):
            return CatalogPick(url, "OvertureDB artwork")
        return CatalogPick(
            None,
            notes=(self._missing(item, f"no {art_type.label} for it"),),
            enabled=self.enabled,
        )

    def collection_art(self, row: MediaCollection, art_type: ArtType) -> CatalogPick:
        """Return OvertureDB's artwork for one collection slot, or why it has none."""
        if art := self._collection_art(row, art_type):
            return CatalogPick(art.url, "OvertureDB artwork")
        return CatalogPick(
            None,
            notes=(self._missing(row, f"no {art_type.label} for it"),),
            enabled=self.enabled,
        )

    def collection_poster_style(
        self, row: MediaCollection, art_type: ArtType
    ) -> CollectionPosterStyle | None:
        """The style of the poster :meth:`collection_art` offers for a slot."""
        art = self._collection_art(row, art_type)
        return art.style if art else None

    def _collection_art(
        self, row: MediaCollection, art_type: ArtType
    ) -> CatalogArt | None:
        entry = self.collections.get(row.tmdb_collection_id or 0)
        if entry is None:
            return None
        return catalog_collection_art(
            entry, art_type, self.collection_posters[row.id or 0]
        )

    def theme(
        self,
        item: MediaItem | MediaCollection,
        sources: Iterable[ThemeRunSource],
    ) -> CatalogPick:
        """Return the first theme a catalog in *sources* offers, or why none does.

        Sources that are not catalogs are not asked. A theme that failed to
        download is offered again, so a failure caused by YouTube at the time
        is tried again by the next run.
        """
        public_item = (
            self.collections.get(item.tmdb_collection_id or 0)
            if isinstance(item, MediaCollection)
            else self.items.get(item.id or 0)
        )
        notes: list[str] = []
        for source in sources:
            if not source.catalog:
                continue
            youtube_id = public_item and _catalog_youtube_id(public_item, source)
            if not youtube_id:
                notes.append(self._theme_missing(item, source))
            else:
                return CatalogPick(youtube_id, f"{source.label} theme")
        if not notes and isinstance(item, MediaCollection):
            notes.append("Collection themes require an OvertureDB or ThemerrDB source")
        return CatalogPick(None, notes=tuple(notes), enabled=self.enabled)

    def _missing(self, item: MediaItem | MediaCollection, what: str) -> str:
        """Say why OvertureDB has nothing: disabled, no entry, or *what*."""
        if not self.enabled:
            return CATALOG_DISABLED
        if (
            isinstance(item, MediaCollection)
            and item.tmdb_collection_id not in self.collections
        ) or (isinstance(item, MediaItem) and item.id not in self.items):
            return "OvertureDB has no entry for it"
        return f"OvertureDB has {what}"

    def _theme_missing(
        self, item: MediaItem | MediaCollection, source: ThemeRunSource
    ) -> str:
        """Say why one catalog has no theme for *item*.

        ThemerrDB's themes arrive with OvertureDB's catalog, so both depend on
        OvertureDB being enabled; only OvertureDB's own entries are its
        "entries", since a ThemerrDB theme may come without one.
        """
        if source is ThemeRunSource.OVERTUREDB:
            return self._missing(item, "no theme for it")
        if not self.enabled:
            return "ThemerrDB needs OvertureDB enabled"
        return "ThemerrDB has no theme for it"


def _catalog_youtube_id(
    public_item: CatalogItem | CatalogCollection, source: ThemeRunSource
) -> str | None:
    """Return one catalog's theme video ID for an entry."""
    match source:
        case ThemeRunSource.OVERTUREDB:
            return public_item.youtube_id_overturedb
        case ThemeRunSource.THEMERRDB:
            return public_item.youtube_id_themerrdb
        case ThemeRunSource.YOUTUBE_SEARCH:
            return None
