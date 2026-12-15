"""Custom filters of the library's titles, tested as collection criteria are.

The server tests each metadata and source condition against what sync stored;
the browser tests library status conditions against the live library list and
combines the results, so status filters follow every change at once.
"""

lazy from overture.domain import MediaType
lazy from overture.schemas.collections import CollectionLibraryCriteria
lazy from overture.schemas.criteria import FieldCondition, FilterGroup
lazy from overture.schemas.library_filters import (
    LibraryFilterCapabilities,
    LibraryFilterMatch,
    LibraryFilterMatchRequest,
)
lazy from overture.services.collections.access import CollectionAccess
lazy from overture.services.collections.criteria import evaluate
lazy from overture.services.collections.discovery import CollectionDiscovery
lazy from overture.services.collections.membership import Membership
lazy from overture.services.collections.validation import CollectionValidator
lazy from overture.utils.collection_fields import FIELDS
lazy from overture.utils.errors import InvalidRequestError


class LibraryFilters:
    """What custom filters can test, and the titles each condition selects."""

    def __init__(
        self,
        *,
        access: CollectionAccess,
        validator: CollectionValidator,
        membership: Membership,
        discovery: CollectionDiscovery,
    ) -> None:
        self._access = access
        self._validator = validator
        self._membership = membership
        self._discovery = discovery

    def capabilities(self, media_type: MediaType) -> LibraryFilterCapabilities:
        """The fields and sources a custom filter of the media type can test.

        A filter tests the titles of every library, so it offers what any
        configured server's titles hold.
        """
        return LibraryFilterCapabilities(
            fields=self._discovery.filter_fields(
                media_type, sorted(self._access.servers.configured_types())
            ),
            sources=self._discovery.capabilities(media_type).sources,
        )

    async def match(self, body: LibraryFilterMatchRequest) -> LibraryFilterMatch:
        """The titles of the media type each condition selects, in every library.

        Raises:
            InvalidRequestError: For a library status condition, which the
                browser tests, or one the library cannot test.
        """
        media_type = body.media_type
        if any(
            isinstance(condition, FieldCondition)
            and FIELDS[condition.field].library_only
            for condition in body.conditions
        ):
            raise InvalidRequestError(
                "Library status conditions are tested in the browser"
            )
        combined = FilterGroup(mode="any", conditions=body.conditions)
        self._validator.library_criteria(
            media_type, combined, self._access.servers.configured_types()
        )
        library_ids = await self._access.libraries.libraries_of(media_type)
        # One scope per library loads the values every condition tests at once.
        scopes = await self._access.libraries.scopes(
            [
                CollectionLibraryCriteria(library_id=library_id, criteria=combined)
                for library_id in library_ids
            ]
        )
        matched: list[set[int]] = [set() for _ in body.conditions]
        for scope in scopes:
            context, _ = await self._membership.context(
                media_type,
                scope.library_id,
                [combined],
                scope.items,
                collection_id=None,
            )
            for selected, condition in zip(matched, body.conditions, strict=True):
                selected.update(
                    item.id
                    for item in evaluate(
                        scope.items, FilterGroup(conditions=[condition]), context
                    )
                )
        return LibraryFilterMatch(item_ids=[sorted(ids) for ids in matched])
