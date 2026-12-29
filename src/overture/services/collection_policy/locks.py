"""The locks that keep collection work apart."""

#: A server listing and its reconciliation must not straddle a remote edit.
COLLECTIONS_LOCK = "collections"


def collection_lock(collection_id: int | None) -> str:
    """The asset lock that changing one collection or its assets takes."""
    return f"collection:{collection_id}"
