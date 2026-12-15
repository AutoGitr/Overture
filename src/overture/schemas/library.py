"""Library REST and WebSocket schemas."""

lazy from collections.abc import Mapping, Sequence
lazy from dataclasses import dataclass
lazy from datetime import datetime
lazy from typing import Any, Literal, Protocol

lazy from pydantic import Field

lazy from overture.db.ledger import (
    HoldsAssets,
    art_source,
    dimensions,
    item_art_status,
    read_asset,
)
lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.models.media_item_copy import SeasonCopy
lazy from overture.db.models.season import Season
lazy from overture.domain import (
    ArtSource,
    AssetStatus,
    BulkItemOperationKind,
    IdAgreement,
    MediaType,
    MetadataIssue,
    ServerAsset,
)
lazy from overture.schemas.assets import (
    AssetRead,
    TitleAssets,
    TitleAssetsSummary,
    asset_read,
    assets_read,
)
lazy from overture.schemas.base import PositiveId, PublicText, StrictBaseModel
lazy from overture.schemas.catalog import CatalogSelections
lazy from overture.schemas.common import SaveSelectionResponse
lazy from overture.schemas.removal import AssetRemoval
lazy from overture.schemas.validators import UniqueList


class ItemCopyRead(StrictBaseModel):
    """One media server's copy of a title, which that server lists."""

    #: The database's number of the server.
    server_id: int
    #: The server's own ID of the title, which its web app opens.
    server_item_id: str
    library_id: str


class _MediaItemBase(StrictBaseModel):
    """Fields shared between full item details and library list summaries."""

    id: int
    media_type: MediaType
    title: str
    #: The lead server's sort title, which leaves out leading articles in
    #: the library's language, or the one someone set there.
    sort_title: str | None = None
    year: int | None = None
    tmdb_id: int | None = None
    tvdb_id: int | None = None
    imdb_id: str | None = None
    monitored: bool = True
    #: The title has a folder in the media folders, where its local art goes.
    has_folder: bool = False
    #: Libraries holding a live copy of the title on a configured server.
    library_ids: list[str] = Field(default_factory=list[str])
    directors: list[str] = Field(default_factory=list[str])
    studio: str | None = None

    #: The poster, background and, for a show, every tracked season's poster,
    #: taken together.
    art_status: AssetStatus = AssetStatus.MISSING
    #: A show's tracked season posters taken together; a show without one is
    #: missing them, and a movie has none to take.
    season_posters_status: AssetStatus | None = None
    #: The version of the poster and background the lead server shows, which
    #: names the image to fetch from it; null when it shows none.
    server_poster_version: str | None = None
    server_background_version: str | None = None
    #: Where a show's tracked season posters come from, each source once.
    season_posters_sources: list[ArtSource] = Field(default_factory=list[ArtSource])
    #: The narrowest tracked season poster's width in pixels, which bounds
    #: them all; null when no season poster's width is known.
    season_posters_width: int | None = None
    has_incorrect_aspect_ratio: bool = False

    # Computed
    catalog_complete: bool = False
    catalog_themerrdb: bool = False
    #: The gaps and conflicts in the title's metadata.
    metadata_issues: list[MetadataIssue] = Field(default_factory=list[MetadataIssue])
    catalog_selections: CatalogSelections | None = Field(
        default=None,
        description=(
            "How each selection compares with the item's OvertureDB entry; "
            "null without an entry."
        ),
    )

    # Timestamps
    last_synced_at: datetime | None = None
    last_matched_at: datetime | None = None
    server_added_at: datetime | None = None


class MediaItemRead(_MediaItemBase):
    """Public media item response."""

    #: The TMDB collection a movie belongs to.
    tmdb_collection_id: int | None = None
    library_collection_id: int | None = None
    folder_path: str | None = None
    #: The copies the configured servers list, in no particular order.
    copies: list[ItemCopyRead] = Field(default_factory=list[ItemCopyRead])
    #: The poster, background and theme.
    assets: TitleAssets
    #: The item's OvertureDB entry, which the catalog view opens.
    catalog_entry_key: str | None = None
    catalog_ids: IdAgreement | None = Field(
        default=None,
        description=(
            "Whether the IDs the item and its OvertureDB entry both carry agree; "
            "null without an entry."
        ),
    )
    created_at: datetime | None = None
    server_removed_at: datetime | None = None


class MediaItemSummary(_MediaItemBase):
    """Compact media item representation returned by library list queries."""

    #: Compact poster, background and theme state.
    assets: TitleAssetsSummary


class MediaItemListResponse(StrictBaseModel):
    """Library item list response."""

    items: list[MediaItemSummary]
    total: int


class SeasonRead(StrictBaseModel):
    """Public season response."""

    id: int
    media_item_id: int
    season_num: int
    title: str | None = None
    episode_count: int = 0
    folder_path: str | None = None
    poster: AssetRead
    #: The version of the poster the lead server shows, which names the image
    #: to fetch from it; null when it shows none.
    server_poster_version: str | None = None
    last_matched_at: datetime | None = None


class LibrarySectionRead(StrictBaseModel):
    """Library selector response."""

    #: Overture's ID of the library, which names its server as well.
    id: str
    title: str
    media_type: MediaType
    #: The database's number of its server.
    server_id: int
    count: int


class FolderRootsResponse(StrictBaseModel):
    """Trusted media folder roots derived from the local DB."""

    movies: list[str]
    shows: list[str]


class CopyFacts(Protocol):
    """What a view of a title shows of a copy: the stored copy, or its columns."""

    @property
    def server_id(self) -> int:
        """The server that holds the copy."""
        ...

    @property
    def server_item_id(self) -> str:
        """The server's ID for the copy."""
        ...

    @property
    def library_id(self) -> str:
        """The library the server lists the copy in."""
        ...

    @property
    def poster_version(self) -> str | None:
        """The server's current poster, as its link names it."""
        ...

    @property
    def background_version(self) -> str | None:
        """The server's current background, as its link names it."""
        ...


def item_metadata_issues(
    item: MediaItem,
    catalog_ids: IdAgreement | None,
    copies: Sequence[CopyFacts],
) -> list[MetadataIssue]:
    """The gaps and conflicts in a title's metadata, in the enum's order."""
    found = {
        MetadataIssue.NO_TMDB_ID: not item.tmdb_id,
        MetadataIssue.NO_TVDB_ID: item.media_type is MediaType.SHOW
        and not item.tvdb_id,
        MetadataIssue.NO_IMDB_ID: not item.imdb_id,
        MetadataIssue.NO_LOCAL_PATH: not item.folder_path,
        MetadataIssue.NO_YEAR: not item.year,
        MetadataIssue.NO_SERVER_ID: not copies,
        MetadataIssue.ID_MISMATCH: catalog_ids == "mismatching",
    }
    return [issue for issue in MetadataIssue if found[issue]]


@dataclass(frozen=True, slots=True)
class ItemFacts:
    """What a title's response reads beyond its own row; callers load it in bulk."""

    #: The title's own poster, background and theme: the loaded item itself,
    #: or rows of their columns when many titles are read at once.
    assets: HoldsAssets
    #: The tracked seasons, which a show's artwork status depends on.
    seasons: Sequence[Season]
    catalog_complete: bool = False
    catalog_themerrdb: bool = False
    #: A movie's directors.
    directors: Sequence[str] = ()
    has_incorrect_aspect_ratio: bool = False
    catalog_entry_key: str | None = None
    catalog_ids: IdAgreement | None = None
    catalog_selections: CatalogSelections | None = None
    library_collection_id: int | None = None
    #: The listed copies, the lead first.
    copies: Sequence[CopyFacts] = ()


def _shared_fields(item: MediaItem, facts: ItemFacts) -> dict[str, Any]:
    """The fields a title's detail and its list view share."""
    lead = next(iter(facts.copies), None)
    art = item_art_status(item.media_type, facts.assets, facts.seasons)
    season_posters = [
        read_asset(season, ServerAsset.SEASON_POSTER) for season in facts.seasons
    ]
    sources = {art_source(poster) for poster in season_posters}
    return {
        # Item metadata stays internal: it serves collection criteria only.
        **item.model_dump(include=set(_MediaItemBase.model_fields)),
        "has_folder": bool(item.folder_path),
        "library_ids": list(dict.fromkeys(copy.library_id for copy in facts.copies)),
        "directors": list(facts.directors),
        "art_status": art.art,
        "season_posters_status": art.season_posters,
        "season_posters_sources": [source for source in ArtSource if source in sources],
        "season_posters_width": min(
            (
                width
                for poster in season_posters
                if (width := dimensions(poster)[0]) is not None
            ),
            default=None,
        ),
        "catalog_complete": facts.catalog_complete,
        "catalog_themerrdb": facts.catalog_themerrdb,
        "catalog_selections": facts.catalog_selections,
        "server_poster_version": lead.poster_version if lead else None,
        "server_background_version": lead.background_version if lead else None,
        "metadata_issues": item_metadata_issues(item, facts.catalog_ids, facts.copies),
        "has_incorrect_aspect_ratio": facts.has_incorrect_aspect_ratio,
    }


def media_item_read_from_model(item: MediaItem, facts: ItemFacts) -> MediaItemRead:
    """Map a persisted media item to the public library item response."""
    return MediaItemRead.model_validate(
        {
            **_shared_fields(item, facts),
            **item.model_dump(include=set(MediaItemRead.model_fields)),
            "assets": assets_read(item),
            "catalog_entry_key": facts.catalog_entry_key,
            "library_collection_id": facts.library_collection_id,
            "catalog_ids": facts.catalog_ids,
            "copies": [
                ItemCopyRead(
                    server_id=copy.server_id,
                    server_item_id=copy.server_item_id,
                    library_id=copy.library_id,
                )
                for copy in facts.copies
            ],
        }
    )


def media_item_summary_from_model(
    item: MediaItem, facts: ItemFacts
) -> MediaItemSummary:
    """Map a persisted media item to the library list's view of it."""
    return MediaItemSummary.model_validate(
        {**_shared_fields(item, facts), "assets": TitleAssetsSummary.of(facts.assets)}
    )


def season_read_from_model(season: Season, lead: SeasonCopy | None) -> SeasonRead:
    """Map a persisted season, with its lead server copy, to its response."""
    return SeasonRead.model_validate(
        {
            **season.model_dump(include=set(SeasonRead.model_fields)),
            "poster": asset_read(read_asset(season, ServerAsset.SEASON_POSTER)),
            "server_poster_version": lead.poster_version if lead else None,
        }
    )


def folder_roots_response(roots: Mapping[str, Sequence[str]]) -> FolderRootsResponse:
    """Map repository folder root data to the public folder-root response."""
    return FolderRootsResponse(
        movies=list(roots.get("movies", [])),
        shows=list(roots.get("shows", [])),
    )


class BulkItemOperation(StrictBaseModel):
    """Apply an operation to item records."""

    item_ids: UniqueList[PositiveId]
    operation: BulkItemOperationKind
    #: What ``artwork`` and ``themes`` remove.
    removal: AssetRemoval = Field(default_factory=AssetRemoval)


class BulkItemOperationResult(StrictBaseModel):
    """The items a bulk operation actually changed."""

    item_ids: list[int]
    operation: BulkItemOperationKind
    #: Items left as they were, and why.
    errors: dict[int, PublicText] = Field(default_factory=dict[int, PublicText])


#: What changed a library item: a sync, or the action of an area of Overture.
type LibraryChangeSource = Literal[
    "sync",
    "incremental_sync",
    "download",
    "art.save",
    "art.remove",
    "art.match",
    "themes.select",
    "themes.remove",
    "library.monitored",
    "library.deleted",
    "assets.art",
    "assets.themes",
    "renamer.rename",
    "renamer.delete",
    "renamer.scan",
    "audit",
    "tmdb.art",
    "tmdb.theme",
]


class LibraryItemUpsertedEvent(StrictBaseModel):
    """WebSocket payload for visible item upserts."""

    item: MediaItemRead
    source: LibraryChangeSource


class LibraryItemRemovedEvent(StrictBaseModel):
    """WebSocket payload for visible item removals."""

    media_item_id: int
    media_type: MediaType
    source: LibraryChangeSource


class ItemUpdatedEvent(StrictBaseModel):
    """WebSocket payload requesting an item refresh."""

    media_item_id: int


class ItemSelectionResponse(StrictBaseModel):
    """A recorded selection and its updated item."""

    selection: SaveSelectionResponse
    item: MediaItemRead
