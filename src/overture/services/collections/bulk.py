"""Running one operation over many collections, each committed on its own."""

lazy from collections.abc import Awaitable, Callable, Mapping

lazy from overture.db.models.media_collection import MediaCollection
lazy from overture.schemas.collections import (
    BulkCollectionOperation,
    BulkCollectionOperationResult,
    CollectionAdoptionRequest,
    CollectionIdentity,
    CollectionPolicyBase,
)
lazy from overture.services.art.collection_art import CollectionArtService
lazy from overture.services.collections.access import CollectionAccess
lazy from overture.services.collections.adoption import CollectionAdoption
lazy from overture.services.collections.display import saved_identity
lazy from overture.services.collections.editor import CollectionEditor
lazy from overture.services.collections.themes import CollectionThemes
lazy from overture.utils.failures import Failure, attempt

type BulkHandler = Callable[[int, BulkCollectionOperation], Awaitable[object]]

#: Bulk operations that change a collection's group or settings, and the
#: settings of its rule each changes.
EDITS: Mapping[str, frozenset[str]] = frozendict(
    {
        "set_group": frozenset(),
        "set_order": frozenset({"order_type"}),
        "set_visibility": frozenset(
            {"collection_mode", "visible_home", "visible_shared", "visible_library"}
        ),
        "apply_sort_title_format": frozenset({"sort_title_format"}),
    }
)


def _edited(
    row: MediaCollection, body: BulkCollectionOperation
) -> tuple[CollectionIdentity, CollectionPolicyBase]:
    """What names the collection, and the choices its rule changes."""
    identity = saved_identity(row)
    if body.operation == "set_group":
        identity.collection_group = body.collection_group
    return identity, CollectionPolicyBase.model_validate(
        body.model_dump(include=set(EDITS[body.operation]), exclude_unset=True)
    )


class CollectionBulk:
    """Apply one operation to many collections, one collection at a time."""

    def __init__(
        self,
        *,
        access: CollectionAccess,
        editor: CollectionEditor,
        adoption: CollectionAdoption,
        art: CollectionArtService,
        themes: CollectionThemes,
    ) -> None:
        self._access = access
        self._editor = editor
        self._handlers: Mapping[str, BulkHandler] = {
            "delete": lambda i, body: editor.delete(i, target=body.delete_target),
            "remove_artwork": lambda i, body: art.remove(i, None, body.removal),
            "remove_themes": lambda i, body: themes.remove(i, body.removal),
            "adopt": lambda i, body: adoption.adopt(
                # The operation is refused without a group, so one is named.
                i,
                CollectionAdoptionRequest.model_validate(
                    {"group": body.collection_group}
                ),
            ),
            "orphan": lambda i, _: adoption.orphan(i),
            "set_monitored": lambda i, body: editor.set_monitored(
                i, monitored=bool(body.monitored)
            ),
            **dict.fromkeys(EDITS, self._edit),
        }

    async def run(self, body: BulkCollectionOperation) -> BulkCollectionOperationResult:
        """Use the single-collection workflows, committing each target independently."""
        handler = self._handlers[body.operation]
        result = BulkCollectionOperationResult()
        for collection_id in body.collection_ids:
            done = await attempt(
                f"{body.operation} of collection {collection_id}",
                handler(collection_id, body),
            )
            if isinstance(done, Failure):
                result.errors[collection_id] = done.reason
            else:
                result.collection_ids.append(collection_id)
        return result

    async def _edit(self, collection_id: int, body: BulkCollectionOperation) -> None:
        # Keep the read and update under the same asset locks.
        async with self._access.locked(collection_id):
            async with self._access.database.read_session() as session:
                row = await self._access.require_managed(session, collection_id)
            identity, choices = _edited(row, body)
            await self._editor.save_locked(row, identity, choices=choices)
        await self._access.updated(collection_id, titles=False)
