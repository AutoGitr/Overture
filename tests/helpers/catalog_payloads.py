"""Catalog files as OvertureDB publishes them, built for a test."""

lazy from collections.abc import Callable
lazy from typing import Any

lazy from sqlmodel.ext.asyncio.session import AsyncSession

lazy from overture.catalog_contract.contract import (
    SCHEMA_VERSION,
    dump_catalog,
)
lazy from overture.schemas.catalog import CatalogSyncStats
lazy from overture.services.catalog import importer

#: Publishes one file on OvertureDB's website; returns the paths requested since.
type Publish = Callable[..., list[str]]


def catalog_payload() -> dict[str, Any]:
    """A catalog in exactly the shape OvertureDB publishes.

    ``generated_at``, ``third_party_notices`` and ``sources`` are the catalog's
    own bookkeeping: Overture stores none of them and must not choke on them.
    """
    return {
        "schema_version": SCHEMA_VERSION,
        "generated_at": "2026-08-26T12:00:00Z",
        "source_revision": "a" * 40,
        "third_party_notices": "THIRD_PARTY_NOTICES.md",
        "entries": [
            {
                "media_type": "show",
                "title": "Breaking Bad",
                "year": 2008,
                "tmdb_id": 1396,
                "tvdb_id": 81189,
                "imdb_id": "tt0903747",
                "poster_url": "https://image.tmdb.org/t/p/original/poster.jpg",
                "background_url": "https://image.tmdb.org/t/p/original/background.jpg",
                "seasons": [
                    {
                        "season_num": 0,
                        "poster_url": "https://image.tmdb.org/t/p/original/s0.jpg",
                    },
                    {
                        "season_num": 1,
                        "poster_url": "https://image.tmdb.org/t/p/original/s1.jpg",
                    },
                ],
                "youtube_id_overturedb": "3U6PSWyv5sc",
                "youtube_id_themerrdb": "secondary12",
            },
            {
                "media_type": "movie",
                "title": "Heat",
                "year": 1995,
                "tmdb_id": 949,
                "tvdb_id": None,
                "imdb_id": "tt0113277",
                "poster_url": "https://image.tmdb.org/t/p/original/heat.jpg",
                "background_url": None,
                "youtube_id_overturedb": None,
                "youtube_id_themerrdb": None,
            },
        ],
    }


def catalog_jsonl(payload: dict[str, Any]) -> bytes:
    """Publish a fixture the way OvertureDB does: a header line, then entries."""
    header: Any = {key: value for key, value in payload.items() if key != "entries"}
    return dump_catalog(header, payload["entries"])


async def import_catalog(
    session: AsyncSession, payload: dict[str, Any]
) -> CatalogSyncStats:
    """Replace the stored catalog with a published *payload*, as a sync does."""
    stats = CatalogSyncStats()
    entries = await importer.read(catalog_jsonl(payload))
    await importer.replace(session, entries, stats)
    await session.commit()
    return stats
