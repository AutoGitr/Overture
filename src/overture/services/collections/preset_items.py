"""What a preset's or file's collections and sets are on this install.

A portable item names media types. Here it spans every library of them, and is
only as smart and ordered as a server holding one can keep it, so it can be
saved as it is.
"""

lazy from collections.abc import Collection, Mapping
lazy from dataclasses import dataclass

lazy from overture.domain import CollectionOrder, MediaType, ServerType
lazy from overture.schemas.collection_additions import (
    NewCollection,
    NewSet,
    PresetItem,
)
lazy from overture.schemas.collection_presets import (
    CollectionPresetFile,
    PortableCollection,
    PortableGroup,
    PortableSet,
)
lazy from overture.schemas.collections import (
    COLLECTION_LIBRARIES_MAX,
    CollectionContentPolicy,
    CollectionGenerator,
    CollectionGroupPolicy,
    CollectionIdentity,
    CollectionLibraryCriteria,
    CollectionRuleWrite,
)
lazy from overture.services.collections.access import CollectionServers
lazy from overture.services.collections.validation import keeps_order

#: The part of a portable item's policy every server can keep.
_KEPT = set(CollectionContentPolicy.model_fields) - {"order_type"}


@dataclass(slots=True, frozen=True)
class PresetFiller:
    """Fills in portable items for the libraries the servers list."""

    #: What each library holds, by its ID.
    libraries: Mapping[str, MediaType]
    servers: CollectionServers

    def items(
        self, file: CollectionPresetFile, *, preset_id: str | None = None
    ) -> list[PresetItem]:
        """Return the file's sets and collections, sets first, each filled in.

        *preset_id* names the OvertureDB preset the file is.
        """
        groups = {group.name.casefold(): group for group in file.groups}
        return [
            *(
                PresetItem(
                    kind="set",
                    name=group.name,
                    addition=self._set(group, group.generator, preset_id),
                )
                for group in file.groups
                if group.generator is not None
            ),
            *(
                PresetItem(
                    kind="collection",
                    name=item.title,
                    addition=self._collection(
                        item,
                        groups.get((item.collection_group or "").casefold()),
                        preset_id,
                    ),
                )
                for item in file.collections
            ),
        ]

    def _holding(self, media_types: Collection[MediaType]) -> dict[str, MediaType]:
        """The libraries of *media_types*, as many as a collection spans."""
        held = [each for each in self.libraries.items() if each[1] in media_types]
        return dict(held[:COLLECTION_LIBRARIES_MAX])

    def _smart(self, held: Collection[str], *, smart: bool) -> bool:
        """Whether it can be smart: only Plex keeps such collections."""
        return smart and ServerType.PLEX in self.servers.server_types(held)

    def _order(
        self,
        order: CollectionOrder | None,
        held: Mapping[str, MediaType],
        *,
        smart: bool,
    ) -> CollectionOrder | None:
        """The order, or none where no server holding it can keep it."""
        if order is None or not keeps_order(
            order,
            set(held.values()),
            smart=smart,
            servers=self.servers.server_types(held),
        ):
            return None
        return order

    def _collection(
        self,
        item: PortableCollection,
        group: PortableGroup | None,
        preset_id: str | None,
    ) -> NewCollection | None:
        held = self._holding(item.criteria.keys())
        if not held:
            return None
        smart = self._smart(held, smart=item.smart)
        rule = CollectionRuleWrite(
            **item.model_dump(include=_KEPT),
            order_type=self._order(item.order_type, held, smart=smart),
            libraries=[
                CollectionLibraryCriteria(
                    library_id=library_id, criteria=item.criteria[media_type]
                )
                for library_id, media_type in held.items()
            ],
            smart=smart,
            limit=item.limit,
        )
        return NewCollection(
            kind="collection",
            **item.model_dump(include=set(CollectionIdentity.model_fields)),
            rule=rule,
            source=item,
            # A set's group keeps what it was saved with.
            source_group=group if group and group.generator is None else None,
            preset_id=preset_id,
        )

    def _set(
        self, group: PortableGroup, portable: PortableSet, preset_id: str | None
    ) -> NewSet | None:
        held = self._holding(portable.media_types)
        if not held:
            return None
        smart = self._smart(held, smart=portable.smart)
        return NewSet(
            kind="set",
            group=group.name,
            policy=CollectionGroupPolicy(
                **group.model_dump(include=_KEPT),
                order_type=self._order(group.order_type, held, smart=smart),
                generator=CollectionGenerator(
                    **portable.model_dump(exclude={"media_types", "smart"}),
                    smart=smart,
                    library_ids=list(held),
                ),
            ),
            source=group,
            preset_id=preset_id,
        )
