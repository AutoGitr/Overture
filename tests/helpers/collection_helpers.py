"""Rows and rules that make a stored collection, in one library unless a test says."""

lazy from collections.abc import Mapping
lazy from typing import Any

lazy from overture.db.ledger import Destination, Evidence, observe, place
lazy from overture.db.models.collection_group import CollectionGroup
lazy from overture.db.models.collection_rule import CollectionRule
lazy from overture.db.models.media_collection import (
    CollectionCopy,
    CollectionLibrary,
    MediaCollection,
)
lazy from overture.domain import (
    CopyState,
    DeliveryChannel,
    FilterField,
    FilterOperator,
    MediaType,
    ServerAsset,
    library_server,
)
lazy from overture.schemas.collections import (
    CollectionLibraryCriteria,
    CollectionRead,
    CollectionRuleWrite,
)
lazy from overture.schemas.criteria import (
    CollectionSource,
    FieldCondition,
    FilterGroup,
    SourceCondition,
    TmdbItemSource,
)
lazy from tests.helpers.factories import build

_CRITERIA = FilterGroup(
    conditions=[SourceCondition(source=TmdbItemSource(tmdb_ids=[1]))]
)


def copy_id(row: MediaCollection) -> str | None:
    """The server's ID of a collection held on one server."""
    return next((copy.server_item_id for copy in row.placed), None)


def server_copy(
    library_id: str = "1:library",
    server_item_id: str | None = None,
    *,
    media_type: MediaType = MediaType.MOVIE,
    criteria: FilterGroup | None = _CRITERIA,
    **fields: Any,
) -> CollectionCopy:
    """What the server of *library_id* has of a collection, for that library alone."""
    return CollectionCopy(
        server_id=library_server(library_id),
        server_item_id=server_item_id,
        libraries=[
            CollectionLibrary(
                library_id=library_id,
                media_type=media_type,
                criteria=criteria.model_dump(mode="json") if criteria else None,
            )
        ],
        **fields,
    )


def behind(detail: CollectionRead) -> bool:
    """Whether a server lacks what Overture says of the collection."""
    return any(copy.state is CopyState.BEHIND for copy in detail.copies)


def managing_rule(collection_id: int) -> CollectionRule:
    """A rule for *collection_id*; without one, a collection only accepts adoption."""
    return CollectionRule(collection_id=collection_id)


def stored_collection(
    *,
    server_item_id: str | None = None,
    media_type: MediaType = MediaType.MOVIE,
    library_id: str = "1:library",
    group: str | None = None,
    **fields: Any,
) -> MediaCollection:
    """A collection held by one library, as a sync or a save stores it."""
    server_path = fields.pop("server_path", None)
    row = build(MediaCollection, **fields)
    if group is not None:
        row.group = CollectionGroup(name=group)
    row.copies.append(
        server_copy(
            library_id, server_item_id, media_type=media_type, server_path=server_path
        )
    )
    return row


def sources(*selected: CollectionSource) -> FilterGroup:
    """Criteria matching what any of the sources holds."""
    return FilterGroup(
        mode="any", conditions=[SourceCondition(source=source) for source in selected]
    )


def on_field(
    field: FilterField, operator: FilterOperator, value: str | float | bool
) -> FieldCondition:
    """A condition testing one field."""
    return FieldCondition(field=field, operator=operator, value=value)


def titles(*tmdb_ids: int) -> FilterGroup:
    """Criteria naming exactly these titles by their TMDB IDs."""
    return sources(TmdbItemSource(tmdb_ids=list(tmdb_ids)))


def library_rule(
    criteria: FilterGroup, library_id: str = "1:movies", **fields: object
) -> CollectionRuleWrite:
    """A rule selecting *criteria* from one library."""
    return spanning_rule({library_id: criteria}, **fields)


def spanning_rule(
    criteria: Mapping[str, FilterGroup], **fields: object
) -> CollectionRuleWrite:
    """A rule selecting each library's *criteria* from it."""
    return CollectionRuleWrite.model_validate(
        {
            "libraries": [
                CollectionLibraryCriteria(library_id=library_id, criteria=selected)
                for library_id, selected in criteria.items()
            ],
            **fields,
        }
    )


def shown_on_server(
    row: MediaCollection,
    *,
    poster: str | None = None,
    background: str | None = None,
    theme: str | None = None,
) -> MediaCollection:
    """Place the row's assets on its first copy and record what that copy shows.

    Each value is what the server names its current image or theme by.
    """
    [first, *_] = row.copies
    copy = Destination(first.server_id, first.server_item_id, DeliveryChannel.UPLOAD)
    for kind, ref in (
        (ServerAsset.POSTER, poster),
        (ServerAsset.BACKGROUND, background),
        (ServerAsset.THEME, theme),
    ):
        place(row, kind, (copy,))
        if ref is not None:
            observe(row, kind, copy, Evidence.DIFFERENT, ref=ref)
    return row
