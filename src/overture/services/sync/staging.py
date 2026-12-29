"""Disk-backed complete provider listing for bounded reconciliation."""

lazy import sqlite3
lazy from collections.abc import AsyncGenerator
lazy from contextlib import asynccontextmanager
lazy from datetime import datetime
lazy from pathlib import Path
lazy from typing import Self

lazy from pydantic import TypeAdapter

lazy from overture.db.session import PAGE_SIZE
lazy from overture.domain import MediaType
lazy from overture.media_servers.adapters import MAX_SEASONS_PER_SHOW, ServerItem
lazy from overture.media_servers.errors import MediaServerError
lazy from overture.utils.threads import owned_thread

_ITEM = TypeAdapter(ServerItem)
_ITEM.rebuild(_types_namespace={"datetime": datetime, "MediaType": MediaType})


#: The listing is discarded with its sync and never read after a crash, so it
#: never waits for the disk; a rejected batch still rolls back. One connection
#: holds its lock throughout: opening or locking it per row cost more than
#: reconciling the row.
_SCHEMA = """
PRAGMA journal_mode=MEMORY;
PRAGMA synchronous=OFF;
PRAGMA temp_store=MEMORY;
PRAGMA locking_mode=EXCLUSIVE;
CREATE TABLE items (
    media_type TEXT NOT NULL,
    server_id TEXT NOT NULL,
    payload BLOB NOT NULL,
    PRIMARY KEY (media_type, server_id)
);
CREATE TEMP TABLE wanted (media_type TEXT, server_id TEXT);
"""


class StagedListing:
    """Store validated provider rows until enumeration has fully succeeded.

    Its calls run one at a time on worker threads, never concurrently.
    """

    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection

    @classmethod
    @asynccontextmanager
    async def at(cls, path: Path) -> AsyncGenerator[Self]:
        """Keep a listing in the file *path* while the context is open."""
        # Opened here, not on a thread, so no cancellation comes before it is owned.
        connection = sqlite3.connect(
            path, isolation_level=None, check_same_thread=False
        )
        try:
            await owned_thread(connection.executescript, _SCHEMA)
            yield cls(connection)
        finally:
            await owned_thread(connection.close)

    async def append(self, batch: list[ServerItem]) -> None:
        """Store a validated batch of the provider's items.

        Raises:
            MediaServerError: An item has no ID or type, or a show has too many seasons.
        """
        if not batch:
            return
        if any(not item.id or not item.media_type for item in batch):
            raise MediaServerError("Media server returned missing item IDs")
        if any(len(item.seasons) > MAX_SEASONS_PER_SHOW for item in batch):
            raise MediaServerError("Media server returned too many seasons")
        try:
            await owned_thread(self._append, batch)
        except sqlite3.IntegrityError as exc:
            raise MediaServerError("Media server returned duplicate item IDs") from exc

    def _append(self, batch: list[ServerItem]) -> None:
        connection = self._connection
        connection.execute("BEGIN")
        try:
            connection.executemany(
                "INSERT INTO items (media_type, server_id, payload) VALUES (?, ?, ?)",
                [(item.media_type, item.id, _ITEM.dump_json(item)) for item in batch],
            )
        except BaseException:
            connection.execute("ROLLBACK")
            raise
        connection.execute("COMMIT")

    async def count(self) -> int:
        """Return how many items the listing holds."""
        return await owned_thread(self._count)

    def _count(self) -> int:
        [count] = self._connection.execute("SELECT count(*) FROM items").fetchone()
        return int(count)

    async def batch(self, after_rowid: int) -> list[tuple[int, ServerItem]]:
        """Return the next page of items after *after_rowid*, with their row IDs."""
        return await owned_thread(self._batch, after_rowid)

    def _batch(self, after_rowid: int) -> list[tuple[int, ServerItem]]:
        rows = self._connection.execute(
            "SELECT rowid, payload FROM items WHERE rowid > ? ORDER BY rowid LIMIT ?",
            (after_rowid, PAGE_SIZE),
        ).fetchall()
        return [(int(rowid), _ITEM.validate_json(payload)) for rowid, payload in rows]

    async def listed(self, keys: list[tuple[str, str]]) -> set[tuple[str, str]]:
        """Return those of *keys*, media types and server IDs, the listing holds."""
        return await owned_thread(self._listed, keys)

    def _listed(self, keys: list[tuple[str, str]]) -> set[tuple[str, str]]:
        connection = self._connection
        connection.execute("DELETE FROM wanted")
        connection.executemany("INSERT INTO wanted VALUES (?, ?)", keys)
        return set(
            connection.execute(
                "SELECT media_type, server_id "
                "FROM items JOIN wanted USING (media_type, server_id)"
            )
        )
