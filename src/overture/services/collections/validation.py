"""The checks every collection write passes before anything is saved."""

lazy from collections.abc import Collection, Iterable, Mapping

lazy from overture.collection_rules.fields import (
    DIMENSIONS,
    available_orders,
    dimension_available,
    field_available,
    field_label,
    field_operators,
    library_field_available,
)
lazy from overture.domain import (
    SMART_CUSTOM_ORDER,
    CollectionMode,
    CollectionOrder,
    MediaType,
    ServerType,
    SetDimension,
    SourceType,
)
lazy from overture.integrations.tmdb import chart_available
lazy from overture.schemas.collections import (
    CollectionGeneratorBase,
    CollectionPolicyBase,
    CollectionRuleWrite,
)
lazy from overture.schemas.criteria import FilterGroup, TmdbChartSource
lazy from overture.services.collection_policy.effective import CollectionPolicy
lazy from overture.services.collections.access import CollectionAccess
lazy from overture.services.collections.sources import SourceResolver
lazy from overture.utils.errors import InvalidRequestError
lazy from overture.utils.text import spoken_list

_PLEX_ONLY_SMART = "Smart collections need a library on a Plex server"


def _sets_plex_display(options: CollectionPolicyBase) -> bool:
    """Whether *options* choose a display only Plex keeps: a mode, a shelf, a filter."""
    return (
        options.collection_mode not in {None, CollectionMode.DEFAULT}
        or bool(
            options.visible_home or options.visible_shared or options.visible_library
        )
        or options.collection_filtering is not None
    )


def keeps_order(
    order: CollectionOrder,
    media_types: Collection[MediaType],
    *,
    smart: bool,
    servers: Collection[ServerType],
) -> bool:
    """Whether some of *servers* can keep collections of *media_types* in *order*."""
    return any(
        all(
            order
            in available_orders(
                server, media_type, smart=smart and server is ServerType.PLEX
            )
            for media_type in media_types
        )
        for server in servers
    )


class CollectionValidator:
    """Refuse what the media servers or the configured sources cannot do.

    A collection may span servers that differ in what they keep: a choice is
    accepted when one of its servers can keep it, and the others fall back to
    their nearest (:mod:`overture.collection_rules.fields`). Criteria belong
    to one library, so they are checked against its server.
    """

    def __init__(self, *, access: CollectionAccess, sources: SourceResolver) -> None:
        self._access = access
        self._sources = sources

    def display(
        self,
        options: CollectionPolicyBase,
        media_types: Collection[MediaType],
        *,
        smart: bool,
        servers: Collection[ServerType],
    ) -> None:
        """Require each display choice to be one some of *servers* can keep."""
        if ServerType.PLEX not in servers and _sets_plex_display(options):
            raise InvalidRequestError("Visibility and home promotion require Plex")
        if options.order_type is not None:
            self.order(options.order_type, media_types, smart=smart, servers=servers)

    @staticmethod
    def order(
        order: CollectionOrder,
        media_types: Collection[MediaType],
        *,
        smart: bool,
        servers: Collection[ServerType],
    ) -> None:
        """Require some of *servers* to keep collections of *media_types* in *order*."""
        if smart and order is CollectionOrder.CUSTOM and ServerType.PLEX in servers:
            raise InvalidRequestError(SMART_CUSTOM_ORDER)
        if not keeps_order(order, media_types, smart=smart, servers=servers):
            raise InvalidRequestError(
                "None of the media servers can order collections this way"
            )

    def criteria(
        self,
        library_id: str,
        media_type: MediaType,
        criteria: FilterGroup,
        *,
        smart: bool,
    ) -> None:
        """Require one library's criteria to be ones its server, or Overture, tests.

        A smart collection is smart only on Plex; on another server Overture
        evaluates the same criteria.
        """
        server = self._access.servers.server_type(library_id)
        smart = smart and server is ServerType.PLEX
        for condition in criteria.field_conditions():
            if not field_available(condition.field, server, media_type, smart=smart):
                label = field_label(condition.field, server)
                raise InvalidRequestError(
                    f"{label} is only available in Plex smart collections"
                    if field_available(condition.field, server, media_type, smart=True)
                    else f"{label} is not available for "
                    f"{self._library_scope(library_id, media_type)}",
                )
            # A condition takes only its field's operators; Plex lacks some.
            if smart and condition.operator not in field_operators(
                condition.field, smart=media_type
            ):
                raise InvalidRequestError(
                    f"{field_label(condition.field, server)} cannot be tested with "
                    f"{condition.operator.label} in Plex smart collections"
                )
        self._sources_available(media_type, criteria)

    def library_criteria(
        self,
        media_type: MediaType,
        criteria: FilterGroup,
        servers: Collection[ServerType],
    ) -> None:
        """Require a library filter to test only what some of *servers*' titles can.

        Raises:
            InvalidRequestError: For a field the libraries' titles cannot be
                tested with, or a source that is unavailable.
        """
        for condition in criteria.field_conditions():
            if not any(
                library_field_available(condition.field, server, media_type)
                for server in servers
            ):
                label = field_label(condition.field, next(iter(servers)))
                raise InvalidRequestError(
                    f"{label} is not available for {media_type.plural} on "
                    f"{spoken_list(server.display_name for server in sorted(servers))}",
                )
        self._sources_available(media_type, criteria)

    def _sources_available(self, media_type: MediaType, criteria: FilterGroup) -> None:
        for condition in criteria.source_conditions():
            self._sources.require(condition.source.type, media_type)
            if isinstance(condition.source, TmdbChartSource) and not chart_available(
                media_type, condition.source.chart
            ):
                raise InvalidRequestError(
                    f"TMDB has no {condition.source.chart.value.replace('_', ' ')} "
                    f"chart of {media_type.plural}",
                )

    def _library_scope(self, library_id: str, media_type: MediaType) -> str:
        """Name a library's titles as a message does: "movies on Plex"."""
        title = self._access.servers.library_provider(library_id).server.title
        return f"{media_type.plural} on {title}"

    def smart(self, library_ids: Iterable[str], *, smart: bool) -> None:
        """Require a smart set to span a Plex library, which alone keeps it smart."""
        if smart and ServerType.PLEX not in self._access.servers.server_types(
            library_ids
        ):
            raise InvalidRequestError(_PLEX_ONLY_SMART)

    def rule(
        self,
        types: Mapping[str, MediaType],
        rule: CollectionRuleWrite,
        policy: CollectionPolicy,
    ) -> None:
        """Check each library's criteria against what that library holds."""
        self.smart(types, smart=rule.smart)
        for library in rule.libraries:
            self.criteria(
                library.library_id,
                types[library.library_id],
                library.criteria,
                smart=rule.smart,
            )
        self.display(
            rule.model_copy(update={"order_type": policy.order_type}),
            set(types.values()),
            smart=rule.smart,
            servers=self._access.servers.server_types(types),
        )

    def generator(
        self, library_id: str, media_type: MediaType, generator: CollectionGeneratorBase
    ) -> None:
        """Require a set's dimension and criteria to suit one of its libraries.

        A smart set is smart on Plex libraries; see :meth:`smart`.
        """
        server = self._access.servers.server_type(library_id)
        smart = generator.smart and server is ServerType.PLEX
        if not dimension_available(generator.dimension, server, media_type):
            raise InvalidRequestError(
                f"{DIMENSIONS[generator.dimension].label} are not available for "
                f"{self._library_scope(library_id, media_type)}",
            )
        if generator.dimension is SetDimension.FRANCHISE:
            self._sources.require(SourceType.TMDB_COLLECTION, media_type)
        # Overture counts values itself, then Plex may evaluate each collection.
        for criteria in generator.criteria_of(media_type):
            self.criteria(library_id, media_type, criteria, smart=False)
            if smart:
                self.criteria(library_id, media_type, criteria, smart=True)
