"""Which of a collection's server copies stand for it, and in what order."""

lazy from collections.abc import Sequence
lazy from typing import NamedTuple

lazy from overture.db.models.media_collection import CollectionCopy, MediaCollection


class CopyKey(NamedTuple):
    """A server collection, by the database's number of its server and its own ID."""

    server_id: int
    server_item_id: str

    @classmethod
    def of(cls, copy: CollectionCopy) -> CopyKey:
        """The server collection a copy is; the server holds one."""
        return cls(copy.server_id, copy.held_id)


def held_copies(
    row: MediaCollection, server_order: Sequence[int]
) -> list[CollectionCopy]:
    """The copies held on the servers in *server_order*, in that order.

    The first is the lead copy, whose images and link stand for the collection,
    as sync reads its images from it.
    """
    rank = {server_id: index for index, server_id in enumerate(server_order)}
    return sorted(
        (copy for copy in row.placed if copy.server_id in rank),
        key=lambda copy: rank[copy.server_id],
    )


def lead_copy(
    row: MediaCollection, server_order: Sequence[int]
) -> CollectionCopy | None:
    """The copy that stands for the collection; ``None`` if no server holds one."""
    return next(iter(held_copies(row, server_order)), None)
