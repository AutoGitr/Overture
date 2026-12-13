"""Stored catalog rows spelled as the contract spells their entries."""

lazy from collections.abc import Sequence
lazy from typing import Any, NamedTuple

lazy from overture.catalog_contract.contract import entry_fields
lazy from overture.db.models.catalog import CatalogCollection, CatalogItem
lazy from overture.domain import CatalogMediaType, CollectionPosterStyle

type Entry = dict[str, Any]


def collection_poster_field(posters: CollectionPosterStyle) -> str:
    """The entry field that is a collection's poster, as *posters* chooses."""
    return f"poster_url_{posters.value}"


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
            if (url := held[collection_poster_field(style)])
        ),
        None,
    )


def catalog_item_entry(item: CatalogItem, season_posters: dict[int, str]) -> Entry:
    """Return a stored movie or show as the contract spells the entry."""
    seasons = [
        {"season_num": number, "poster_url": url}
        for number, url in sorted(season_posters.items())
    ]
    entry: Entry = {
        name: seasons if name == "seasons" else getattr(item, name)
        for name in entry_fields(item.media_type)
    }
    if item.no_theme:
        entry["no_theme"] = True
    return entry


def catalog_collection_entry(collection: CatalogCollection) -> Entry:
    """Return a stored collection as the contract spells the entry."""
    entry: Entry = {
        name: CatalogMediaType.COLLECTION.value
        if name == "media_type"
        else getattr(collection, name)
        for name in entry_fields(CatalogMediaType.COLLECTION)
    }
    if collection.no_theme:
        entry["no_theme"] = True
    return entry
