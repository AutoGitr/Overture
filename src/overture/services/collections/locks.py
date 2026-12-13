"""The lock that keeps collection work apart."""

#: A server listing and its reconciliation must not straddle a remote edit.
COLLECTIONS_LOCK = "collections"
