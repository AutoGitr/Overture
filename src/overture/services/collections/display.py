"""What the media servers show for a collection, by its policy."""

lazy from dataclasses import dataclass

lazy from overture.collection_rules.formats import (
    InvalidFormatError,
    format_sort_title,
    format_summary,
)
lazy from overture.db.models.media_collection import MediaCollection
lazy from overture.domain import CollectionFiltering
lazy from overture.schemas.collections import CollectionWrite
lazy from overture.services.collection_policy.effective import CollectionPolicy


def saved_identity(row: MediaCollection) -> CollectionWrite:
    """What names *row* as it is saved."""
    return CollectionWrite(
        title=row.title,
        collection_group=row.group_name,
        tmdb_collection_id=row.tmdb_collection_id,
    )


@dataclass(slots=True, frozen=True)
class Shown:
    """What the media servers show beside a collection's title."""

    summary: str | None
    sort_title: str | None


def shown(row: MediaCollection, policy: CollectionPolicy) -> Shown:
    """What the servers show for *row*, by its title, group and *policy*.

    *policy* is the collection's own, with its rule's choices. The summary its
    server had stands in without a template, else its list's description. One
    Overture does not manage shows what its server holds.

    Raises:
        InvalidFormatError: A template cannot be filled in.
    """
    if row.rule is None:
        return Shown(row.summary, row.sort_title)
    title, group = row.title, row.group_name
    source_summary = row.rule.source_summary
    return Shown(
        sort_title=format_sort_title(policy.sort_title_format, title=title, group=group)
        if policy.sort_title_format
        else None,
        summary=format_summary(
            policy.summary_format,
            title=title,
            group=group,
            start_date=policy.active_start_mmdd,
            end_date=policy.active_end_mmdd,
            summary=row.summary_source,
            source_summary=source_summary,
        )
        if policy.summary_format
        else row.summary_source or source_summary,
    )


def displayed(row: MediaCollection, policy: CollectionPolicy) -> Shown:
    """What :func:`shown` gives, or neither when a template cannot be filled in.

    A default can come to break a collection saved before it changed.
    """
    try:
        return shown(row, policy)
    except InvalidFormatError:
        return Shown(summary=None, sort_title=None)


def filtering(policy: CollectionPolicy, *, smart: bool) -> CollectionFiltering | None:
    """Whose filter Plex applies, where the collection says so.

    Plex filters every collection for its owner, so only a smart one says so.
    """
    return (
        policy.collection_filtering
        if smart or policy.collection_filtering is not CollectionFiltering.ADMIN
        else None
    )
