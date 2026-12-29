"""What a catalog entry holds for each thing Overture asks of it."""

lazy from collections.abc import Sequence
lazy from typing import NamedTuple

lazy from overture.catalog_contract.contract import (
    CollectionPosterField,
    Entry,
    season_posters,
)
lazy from overture.db.models.settings import AppSettings
lazy from overture.domain import ArtType, CollectionPosterStyle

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


def settles_theme(entry: Entry, settings: AppSettings) -> bool:
    """Whether OvertureDB holds a theme, or a trusted word that there is none."""
    return bool(
        entry["youtube_id_overturedb"]
        or (settings.overturedb_no_theme and entry.get("no_theme"))
    )


def catalog_title_art(
    entry: Entry, art_type: ArtType, season_num: int | None
) -> str | None:
    """Return the link a movie's or show's entry holds for one art slot."""
    if art_type is ArtType.POSTER:
        return entry.get("poster_url")
    if art_type is ArtType.BACKGROUND:
        return entry["background_url"]
    return None if season_num is None else season_posters(entry).get(season_num)


class CatalogArt(NamedTuple):
    """Artwork an OvertureDB entry holds for one slot."""

    url: str
    #: Which of the entry's posters it is; ``None`` for a background.
    style: CollectionPosterStyle | None


def catalog_collection_poster(
    entry: Entry, posters: Sequence[CollectionPosterStyle]
) -> CatalogArt | None:
    """The first poster of the styles *posters* orders that the entry holds."""
    return next(
        (
            CatalogArt(url, style)
            for style in posters
            if (url := entry.get(COLLECTION_POSTER_FIELD[style]))
        ),
        None,
    )
