"""Stream catalog validation through an operation-owned SQLite snapshot."""

lazy import json
lazy import sqlite3
lazy import zlib
lazy from datetime import datetime
lazy from pathlib import Path
lazy from typing import Any, cast

lazy import httpx2
lazy from sqlmodel import insert
lazy from sqlmodel.ext.asyncio.session import AsyncSession

lazy from overture.catalog_contract.contract import (
    SCHEMA_VERSION,
    entry_identities,
    read_catalog,
)
lazy from overture.config import Settings
lazy from overture.db.models.catalog import (
    CatalogCollection,
    CatalogItem,
    CatalogItemSeason,
)
lazy from overture.db.session import PAGE_SIZE
lazy from overture.domain import CatalogMediaType
lazy from overture.integrations.http import create_client
lazy from overture.repositories.catalog import CatalogRepository
lazy from overture.schemas.catalog import CatalogSyncStats
lazy from overture.services.catalog import remote
lazy from overture.utils.errors import UpstreamError
lazy from overture.utils.hashing import Sha256
lazy from overture.utils.scratch import scratch_database
lazy from overture.utils.threads import owned_thread


async def _stream_gzip(
    client: httpx2.AsyncClient, url: str, path: Path
) -> tuple[int, int, str]:
    """Stream one complete gzip member from *url* to *path*, returning sizes + hash."""
    decoder = zlib.decompressobj(zlib.MAX_WBITS | 16)
    hasher = Sha256()
    compressed = expanded = 0
    with path.open("wb") as stream:
        async with remote.download(client, url, name="The catalog") as chunks:
            async for chunk in chunks:
                compressed += len(chunk)
                if compressed > remote.MAX_CATALOG_COMPRESSED_BYTES:
                    raise UpstreamError("Catalog exceeds compressed size limit")
                hasher.update(chunk)
                pending = chunk
                while pending:
                    data = decoder.decompress(pending, 64 * 1024)
                    pending = decoder.unconsumed_tail
                    expanded += len(data)
                    if expanded > remote.MAX_CATALOG_UNCOMPRESSED_BYTES:
                        raise UpstreamError("Catalog exceeds decompressed size limit")
                    await owned_thread(stream.write, data)
    if not decoder.eof or decoder.unused_data:
        raise UpstreamError("Catalog is not one complete gzip stream")
    return compressed, expanded, hasher.hexdigest()


async def download(
    path: Path,
    stats: CatalogSyncStats,
    *,
    previous_sha256: str | None = None,
) -> str | None:
    """Stream the verified gzip catalog to *path*, returning its SHA-256.

    Returns:
        ``None``, downloading nothing, when the published catalog is the one
        *previous_sha256* names.

    Raises:
        UpstreamError: When the catalog cannot be downloaded or verified.
    """
    url = remote.CATALOG_URL
    try:
        async with create_client(follow_redirects=True) as client:
            expected = await remote.fetch_expected_sha256(client, url)
            if previous_sha256 is not None and expected == previous_sha256:
                return None
            compressed, expanded, digest = await _stream_gzip(client, url, path)
    except zlib.error as exc:
        raise UpstreamError("Catalog is not one complete gzip stream") from exc
    if digest != expected:
        raise UpstreamError("Catalog failed SHA256SUMS verification")
    stats.catalog_url = url
    stats.catalog_bytes = compressed
    stats.catalog_uncompressed_bytes = expanded
    stats.schema_version = SCHEMA_VERSION
    return digest


def _stage(path: Path, database: Path) -> int:
    """Validate one entry line at a time; enforce uniqueness with SQLite indexes."""
    with scratch_database(database) as stage, path.open("rb") as stream:
        stage.execute(
            "CREATE TABLE entries (id INTEGER PRIMARY KEY, data TEXT NOT NULL)"
        )
        stage.execute(
            "CREATE TABLE identities (kind TEXT, provider TEXT, value TEXT, "
            "PRIMARY KEY(kind, provider, value))"
        )
        count = 0
        try:
            for count, entry in enumerate(read_catalog(stream), start=1):
                for kind, provider, value in entry_identities(entry):
                    stage.execute(
                        "INSERT INTO identities VALUES (?, ?, ?)",
                        (kind, provider, str(value)),
                    )
                stage.execute(
                    "INSERT INTO entries VALUES (?, ?)", (count, json.dumps(entry))
                )
            stage.commit()
        except sqlite3.IntegrityError as exc:
            raise UpstreamError("Duplicate catalog identity") from exc
        except ValueError as exc:
            raise UpstreamError(str(exc)) from exc
    return count


def _batch(database: Path, after: int) -> list[tuple[int, dict[str, Any]]]:
    with scratch_database(database) as stage:
        return [
            (int(key), cast("dict[str, Any]", json.loads(value)))
            for key, value in stage.execute(
                "SELECT id, data FROM entries WHERE id > ? ORDER BY id LIMIT ?",
                (after, PAGE_SIZE),
            )
        ]


async def prepare(path: Path, database: Path, *, app_config: Settings) -> int:
    """Finish all schema, identity and URL validation before live replacement."""
    count = await owned_thread(_stage, path, database)
    after = 0
    while batch := await owned_thread(_batch, database, after):
        await remote.check_catalog_urls(
            [entry for _, entry in batch], app_config=app_config
        )
        after = batch[-1][0]
    return count


async def replace(
    session: AsyncSession,
    database: Path,
    synced_at: datetime,
    stats: CatalogSyncStats,
) -> None:
    """Atomically replace live rows using bounded bulk inserts."""
    await CatalogRepository(session).clear_catalog()
    after = 0
    while batch := await owned_thread(_batch, database, after):
        items: list[dict[str, Any]] = []
        collections: list[dict[str, Any]] = []
        seasons: list[dict[str, Any]] = []
        for key, entry in batch:
            values = {name: value for name, value in entry.items() if name != "seasons"}
            # Bulk inserts need every row to name the same columns.
            row = {
                **values,
                "no_theme": bool(entry.get("no_theme")),
                "id": key,
                "catalog_synced_at": synced_at,
            }
            if entry["media_type"] == CatalogMediaType.COLLECTION:
                del row["media_type"]
                collections.append(row)
                stats.collections += 1
                continue
            items.append(row)
            seasons.extend(
                {"catalog_item_id": key, **season}
                for season in entry.get("seasons", [])
            )
            stats.items += 1
            if entry["media_type"] == CatalogMediaType.MOVIE:
                stats.movies += 1
            else:
                stats.shows += 1
        if items:
            await session.exec(insert(CatalogItem), params=items)
        if collections:
            await session.exec(insert(CatalogCollection), params=collections)
        if seasons:
            await session.exec(insert(CatalogItemSeason), params=seasons)
        stats.seasons += len(seasons)
        after = batch[-1][0]
