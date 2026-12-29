"""Library REST and WebSocket schemas."""

lazy from datetime import datetime

lazy from pydantic import Field

lazy from overture.domain import (
    ArtSource,
    AssetStatus,
    IdAgreement,
    MediaType,
    MetadataIssue,
)
lazy from overture.schemas.assets import AssetRead, TitleAssets, TitleAssetsSummary
lazy from overture.schemas.base import PositiveId, StrictBaseModel
lazy from overture.schemas.catalog import CatalogSelections
lazy from overture.schemas.common import SaveSelectionResponse
lazy from overture.schemas.validators import UniqueList


class ItemCopyRead(StrictBaseModel):
    """One media server's copy of a title, which that server lists."""

    #: The database's number of the server.
    server_id: int
    #: The server's own ID of the title, which its web app opens.
    server_item_id: str
    library_id: str


class MediaItemBase(StrictBaseModel):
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


class MediaItemRead(MediaItemBase):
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
    #: The themes OvertureDB and ThemerrDB hold for the title.
    youtube_id_overturedb: str | None = None
    youtube_id_themerrdb: str | None = None
    catalog_ids: IdAgreement | None = Field(
        default=None,
        description=(
            "Whether the IDs the item and its OvertureDB entry both carry agree; "
            "null without an entry."
        ),
    )
    created_at: datetime | None = None
    server_removed_at: datetime | None = None


class MediaItemSummary(MediaItemBase):
    """Compact media item representation returned by library list queries."""

    #: Compact poster, background and theme state.
    assets: TitleAssetsSummary


class MediaItemListResponse(StrictBaseModel):
    """Library item list response."""

    items: list[MediaItemSummary]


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


class ItemIds(StrictBaseModel):
    """Titles to change, or those a change reached."""

    item_ids: UniqueList[PositiveId]


class ItemsMonitored(ItemIds):
    """Whether titles are monitored."""

    monitored: bool


class LibraryItemUpsertedEvent(StrictBaseModel):
    """WebSocket payload for visible item upserts."""

    item: MediaItemRead


class ItemSelectionResponse(StrictBaseModel):
    """A recorded selection and its updated item."""

    selection: SaveSelectionResponse
    item: MediaItemRead
