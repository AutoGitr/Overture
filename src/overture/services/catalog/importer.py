"""Download the published catalog and replace the stored one with it."""

lazy import zlib
lazy from collections import Counter

lazy from sqlmodel import delete, insert
lazy from sqlmodel.ext.asyncio.session import AsyncSession

lazy from overture.catalog_contract.contract import (
    IDENTITY_FIELDS,
    SCHEMA_VERSION,
    Entry,
    read_catalog,
)
lazy from overture.db.models.catalog import StoredEntry
lazy from overture.integrations.http import create_client
lazy from overture.schemas.catalog import CatalogSyncStats
lazy from overture.services.catalog import remote
lazy from overture.utils.errors import UpstreamError
lazy from overture.utils.threads import owned_thread

_COMPLETE_STREAM = "Catalog is not one complete gzip stream"


async def download(
    stats: CatalogSyncStats, *, previous_sha256: str | None = None
) -> tuple[str, bytes] | None:
    """Return the published catalog's SHA-256 and its unpacked JSON Lines.

    Returns:
        ``None``, downloading nothing, when the published catalog is the one
        *previous_sha256* names.

    Raises:
        UpstreamError: When the catalog cannot be downloaded or verified.
    """
    url = remote.CATALOG_URL
    async with create_client(follow_redirects=True) as client:
        expected = await remote.fetch_expected_sha256(client, url)
        if expected == previous_sha256:
            return None
        compressed = await remote.read_verified(
            client,
            url,
            remote.MAX_CATALOG_COMPRESSED_BYTES,
            name="The catalog",
            sha256=expected,
        )
    data = await owned_thread(_unpack, compressed)
    stats.catalog_url = url
    stats.catalog_bytes = len(compressed)
    stats.catalog_uncompressed_bytes = len(data)
    stats.schema_version = SCHEMA_VERSION
    return expected, data


def _unpack(compressed: bytes) -> bytes:
    limit = remote.MAX_CATALOG_UNCOMPRESSED_BYTES
    decoder = zlib.decompressobj(zlib.MAX_WBITS | 16)
    try:
        data = decoder.decompress(compressed, limit + 1)
    except zlib.error as exc:
        raise UpstreamError(_COMPLETE_STREAM) from exc
    if len(data) > limit:
        raise UpstreamError("Catalog exceeds decompressed size limit")
    if not decoder.eof or decoder.unused_data:
        raise UpstreamError(_COMPLETE_STREAM)
    return data


async def read(data: bytes) -> list[Entry]:
    """Return the entries of an unpacked catalog.

    Raises:
        UpstreamError: When any of it breaks the catalog contract.
    """
    try:
        return await owned_thread(read_catalog, data)
    except ValueError as exc:
        raise UpstreamError(str(exc)) from exc


async def replace(
    session: AsyncSession, entries: list[Entry], stats: CatalogSyncStats
) -> None:
    """Replace the stored catalog with *entries* and count them in *stats*."""
    await session.exec(delete(StoredEntry))
    if entries:
        await session.exec(
            insert(StoredEntry),
            params=[
                {
                    **{
                        name: entry.get(name)
                        for name in ("media_type", *IDENTITY_FIELDS)
                    },
                    "entry": entry,
                }
                for entry in entries
            ],
        )
    kinds = Counter(entry["media_type"] for entry in entries)
    stats.entries = len(entries)
    stats.movies = kinds["movie"]
    stats.shows = kinds["show"]
    stats.items = stats.movies + stats.shows
    stats.collections = kinds["collection"]
    stats.seasons = sum(len(entry.get("seasons", [])) for entry in entries)
