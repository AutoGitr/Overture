"""How a stored title and its seasons read as library responses."""

lazy from collections.abc import Sequence
lazy from dataclasses import dataclass
lazy from typing import Any, Protocol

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
    IdAgreement,
    MediaType,
    MetadataIssue,
    ServerAsset,
)
lazy from overture.schemas.catalog import CatalogSelections
lazy from overture.schemas.library import (
    ItemCopyRead,
    MediaItemBase,
    MediaItemRead,
    MediaItemSummary,
    SeasonRead,
)
lazy from overture.services.asset_reads import (
    asset_read,
    assets_read,
    title_assets_summary,
)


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
        **item.model_dump(include=set(MediaItemBase.model_fields)),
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
        {**_shared_fields(item, facts), "assets": title_assets_summary(facts.assets)}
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
