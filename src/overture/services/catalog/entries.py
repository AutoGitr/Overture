"""Stored catalog rows spelled as the contract spells their entries."""

lazy from collections.abc import Sequence
lazy from typing import NamedTuple

lazy from overture.catalog_contract.contract import (
    CollectionPosterField,
    Entry,
    SeasonEntry,
    entry_file_stem,
)
lazy from overture.db.models.catalog import CatalogCollection, CatalogItem
lazy from overture.domain import CollectionPosterStyle, MediaType

#: The entry field that holds a collection's poster of each style.
COLLECTION_POSTER_FIELD: frozendict[CollectionPosterStyle, CollectionPosterField] = (
    frozendict(
        {
            CollectionPosterStyle.INDIVIDUAL: "poster_url_individual",
            CollectionPosterStyle.MATTE: "poster_url_matte",
            CollectionPosterStyle.OVERLAY: "poster_url_overlay",
        }
    )
)


class CatalogArt(NamedTuple):
    """Artwork an OvertureDB entry holds for one slot."""

    url: str
    #: Which of the entry's posters it is; ``None`` for a background.
    style: CollectionPosterStyle | None


def catalog_collection_poster(
    entry: CatalogCollection, posters: Sequence[CollectionPosterStyle]
) -> CatalogArt | None:
    """The first poster of the styles *posters* orders that the entry holds."""
    held = catalog_collection_entry(entry)
    return next(
        (
            CatalogArt(url, style)
            for style in posters
            if (url := held.get(COLLECTION_POSTER_FIELD[style]))
        ),
        None,
    )


def catalog_item_key(item: CatalogItem) -> str:
    """The name of a stored movie's or show's entry, such as ``tmdb-603``."""
    return entry_file_stem(
        {"tmdb_id": item.tmdb_id, "tvdb_id": item.tvdb_id, "imdb_id": item.imdb_id}
    )


def catalog_item_entry(item: CatalogItem, season_posters: dict[int, str]) -> Entry:
    """Return a stored movie or show as the contract spells the entry."""
    seasons: list[SeasonEntry] = [
        {"season_num": number, "poster_url": url}
        for number, url in sorted(season_posters.items())
    ]
    entry: Entry = {
        "media_type": item.media_type.value,
        # The contract requires a title, though the column allows none.
        "title": item.title or "",
        "year": item.year,
        "tmdb_id": item.tmdb_id,
        "tvdb_id": item.tvdb_id,
        "imdb_id": item.imdb_id,
        "poster_url": item.poster_url,
        "background_url": item.background_url,
        "youtube_id_overturedb": item.youtube_id_overturedb,
        "youtube_id_themerrdb": item.youtube_id_themerrdb,
    }
    if item.media_type is MediaType.SHOW:
        entry["seasons"] = seasons
    if item.no_theme:
        entry["no_theme"] = True
    return entry


def catalog_collection_entry(collection: CatalogCollection) -> Entry:
    """Return a stored collection as the contract spells the entry."""
    entry: Entry = {
        "media_type": "collection",
        "title": collection.title,
        "tmdb_id": collection.tmdb_id,
        "poster_url_individual": collection.poster_url_individual,
        "poster_url_matte": collection.poster_url_matte,
        "poster_url_overlay": collection.poster_url_overlay,
        "background_url": collection.background_url,
        "youtube_id_overturedb": collection.youtube_id_overturedb,
        "youtube_id_themerrdb": collection.youtube_id_themerrdb,
    }
    if collection.no_theme:
        entry["no_theme"] = True
    return entry
