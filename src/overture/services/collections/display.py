"""What the media servers show for a collection, by its policy."""

lazy from overture.collection_rules.formats import format_sort_title, format_summary
lazy from overture.db.models.media_collection import MediaCollection
lazy from overture.domain import CollectionFiltering, CollectionKind
lazy from overture.schemas.collections import CollectionWrite
lazy from overture.services.collection_policy.effective import CollectionPolicy


def saved_identity(row: MediaCollection) -> CollectionWrite:
    """What names *row* as it is saved."""
    return CollectionWrite(
        title=row.title,
        collection_group=row.group_name,
        tmdb_collection_id=row.tmdb_collection_id,
    )


def show(row: MediaCollection, policy: CollectionPolicy) -> None:
    """Set what the servers show for *row*, by its title, group and *policy*.

    *policy* is the collection's own, with its rule's choices. The summary its
    server had stands in without a template, else its list's description.

    Raises:
        InvalidFormatError: A template cannot be filled in.
    """
    title, group = row.title, row.group_name
    source_summary = row.rule.source_summary if row.rule else None
    row.sort_title = (
        format_sort_title(policy.sort_title_format, title=title, group=group)
        if policy.sort_title_format
        else None
    )
    row.summary = (
        format_summary(
            policy.summary_format,
            title=title,
            group=group,
            start_date=policy.active_start_mmdd,
            end_date=policy.active_end_mmdd,
            summary=row.summary_source,
            source_summary=source_summary,
        )
        if policy.summary_format
        else row.summary_source or source_summary
    )
    row.order_type = policy.order_type
    row.collection_mode = policy.collection_mode
    # Plex filters every collection for its owner, so only a smart one says so.
    row.collection_filtering = (
        policy.collection_filtering
        if row.kind is CollectionKind.SMART
        or policy.collection_filtering is not CollectionFiltering.ADMIN
        else None
    )
    row.visible_home = policy.visible_home
    row.visible_shared = policy.visible_shared
    row.visible_library = policy.visible_library
