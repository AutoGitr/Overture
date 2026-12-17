"""Catalog parsing and candidate edge cases."""

lazy import gzip
lazy import json
lazy from pathlib import Path
lazy from typing import Any

lazy import httpx2
lazy import pytest
lazy from sqlmodel import select
lazy from sqlmodel.ext.asyncio.session import AsyncSession

lazy import overture.services.catalog.remote as catalog_mod
lazy from overture.catalog_contract.contract import (
    PRESET_VERSION,
    SCHEMA_VERSION,
    dump_presets,
    read_catalog,
)
lazy from overture.config import Settings
lazy from overture.db.models.catalog import CatalogCollection, CatalogItem
lazy from overture.db.models.media_item import MediaItem
lazy from overture.domain import ArtType, MediaType, ThemeRunSource
lazy from overture.repositories.catalog import CatalogRepository
lazy from overture.schemas.catalog import CatalogSyncStats
lazy from overture.services.catalog import presets as catalog_presets
lazy from overture.services.catalog import staging
lazy from overture.services.catalog.index import CatalogIndex
lazy from overture.services.catalog.lookup import (
    build_candidate,
    get_art_candidates,
    sources_for,
)
lazy from overture.utils.errors import UpstreamError
lazy from overture.utils.hashing import sha256_digest
lazy from overture.utils.time import utc_now
lazy from tests.helpers.asset_run_helpers import disable_catalog
lazy from tests.helpers.catalog_payloads import catalog_jsonl, catalog_payload
lazy from tests.helpers.collection_helpers import stored_collection
lazy from tests.helpers.http_mock import RecordingMockTransport


def catalog_with_entry(**overrides: Any) -> dict[str, Any]:
    """Return the fixture catalog with its show entry patched."""
    payload = catalog_payload()
    payload["entries"][0] = {**payload["entries"][0], **overrides}
    return payload


def test_read_catalog_reads_the_published_entry_shape() -> None:
    show, movie = read_catalog(catalog_jsonl(catalog_payload()).splitlines())

    assert show["media_type"] == "show"
    assert show.get("tvdb_id") == 81189
    assert show["youtube_id_overturedb"] == "3U6PSWyv5sc"
    assert show["youtube_id_themerrdb"] == "secondary12"
    assert [season["season_num"] for season in show.get("seasons", [])] == [0, 1]

    assert movie["media_type"] == "movie"
    assert movie.get("tvdb_id", 0) is None
    assert movie["youtube_id_themerrdb"] is None
    assert movie.get("seasons", []) == []


def test_read_catalog_rejects_anything_but_the_contract() -> None:
    """Overture converts nothing, so a value of the wrong shape is a failed sync."""
    rejected: tuple[bytes, ...] = (
        b"",
        b"[]\n",
        b'{"entries": []}\n',
        json.dumps(catalog_payload()).encode(),
        catalog_jsonl({**catalog_payload(), "schema_version": 999}),
        catalog_jsonl({**catalog_payload(), "schema_version": SCHEMA_VERSION - 1}),
        catalog_jsonl(catalog_with_entry(media_type="unsupported")),
        catalog_jsonl(catalog_with_entry(tmdb_id="1396")),
        catalog_jsonl(catalog_with_entry(year="2008")),
        catalog_jsonl(catalog_with_entry(youtube_id_themerrdb="invalid")),
        catalog_jsonl(catalog_with_entry(youtube_id_themerrdb="secondary12\n")),
        catalog_jsonl(
            catalog_with_entry(
                youtube_id_overturedb="same_id_123",
                youtube_id_themerrdb="same_id_123",
            )
        ),
        catalog_jsonl(
            catalog_with_entry(
                seasons=[{"poster_url": "https://image.tmdb.org/t/p/original/a.jpg"}]
            )
        ),
        catalog_jsonl(catalog_payload()).replace(
            b'"title":"Heat"', b'"title":"Heat","title":"Heat"'
        ),
    )
    for content in rejected:
        with pytest.raises(ValueError, match=r".+"):
            list(read_catalog(content.splitlines()))


def test_catalog_candidate_shapes_source_and_preview() -> None:
    candidate = build_candidate(
        "https://image.tmdb.org/t/p/original/poster.jpg", ArtType.POSTER
    )

    assert candidate is not None
    assert candidate.source == "tmdb"
    assert candidate.url.endswith("/poster.jpg")
    assert candidate.preview_url == "https://image.tmdb.org/t/p/w342/poster.jpg"
    assert build_candidate(None, ArtType.POSTER) is None


def _catalog_transport(
    compressed: bytes, *, digest: str | None = None
) -> RecordingMockTransport:
    published = digest if digest is not None else sha256_digest(compressed)
    checksums = f"{published}  catalog.jsonl.gz\n".encode()
    return RecordingMockTransport(
        lambda request: httpx2.Response(
            200,
            content=checksums
            if request.url.path.endswith("/SHA256SUMS")
            else compressed,
        )
    )


async def test_download_catalog_streams_the_gzip_catalog_and_reports_stats(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setattr(
        catalog_mod,
        "CATALOG_URL",
        "https://acme.github.io/db/catalog.jsonl.gz",
    )
    content = catalog_jsonl(catalog_payload())
    compressed = gzip.compress(content)
    expected = sha256_digest(compressed)
    transport = _catalog_transport(compressed)

    original_async_client = httpx2.AsyncClient

    def mock_client(*args: Any, **kwargs: Any) -> httpx2.AsyncClient:
        kwargs["transport"] = transport
        return original_async_client(*args, **kwargs)

    monkeypatch.setattr(staging, "create_client", mock_client)

    path = tmp_path / "catalog.jsonl"
    stats = CatalogSyncStats()
    digest = await staging.download(path, stats)

    assert transport.called
    assert digest == expected
    assert path.read_bytes() == content
    assert stats.catalog_url == "https://acme.github.io/db/catalog.jsonl.gz"
    assert stats.catalog_bytes == len(compressed)
    assert stats.schema_version == SCHEMA_VERSION

    unchanged = tmp_path / "unchanged.jsonl"
    assert (
        await staging.download(unchanged, CatalogSyncStats(), previous_sha256=expected)
        is None
    )
    assert not unchanged.exists()


async def test_download_catalog_rejects_mismatched_checksum(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setattr(
        catalog_mod,
        "CATALOG_URL",
        "https://acme.github.io/db/catalog.jsonl.gz",
    )
    compressed = gzip.compress(catalog_jsonl(catalog_payload()))
    transport = _catalog_transport(compressed, digest="0" * 64)
    original_async_client = httpx2.AsyncClient

    def mock_client(*args: Any, **kwargs: Any) -> httpx2.AsyncClient:
        kwargs["transport"] = transport
        return original_async_client(*args, **kwargs)

    monkeypatch.setattr(staging, "create_client", mock_client)
    with pytest.raises(UpstreamError, match="SHA256SUMS verification"):
        await staging.download(tmp_path / "catalog.jsonl", CatalogSyncStats())


async def test_fetch_presets_verifies_checksums(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        catalog_mod,
        "PRESETS_URL",
        "https://acme.github.io/db/presets.json",
    )
    payload = dump_presets(
        {"generated_at": "2026-11-01T00:00:00Z", "source_revision": "a" * 40},
        [
            {
                "id": "charts",
                "preset_version": PRESET_VERSION,
                "name": "Charts",
                "category": "charts",
                "description": "Popular movies.",
                "groups": [],
                "collections": [
                    {
                        "title": "Trending",
                        "criteria": {
                            "movie": {"mode": "all", "conditions": [], "groups": []}
                        },
                    }
                ],
            }
        ],
    )
    good_sums = f"{sha256_digest(payload)}  presets.json\n".encode()
    bad_sums = f"{'0' * 64}  presets.json\n".encode()
    original_async_client = httpx2.AsyncClient
    checksums = good_sums

    def mock_client(*args: Any, **kwargs: Any) -> httpx2.AsyncClient:
        kwargs["transport"] = RecordingMockTransport(
            lambda request: httpx2.Response(
                200,
                content=checksums
                if request.url.path.endswith("/SHA256SUMS")
                else payload,
            )
        )
        return original_async_client(*args, **kwargs)

    monkeypatch.setattr(catalog_presets, "create_client", mock_client)
    header, presets = await catalog_presets.fetch_presets()
    assert header["source_revision"] == "a" * 40
    assert len(presets) == 1

    checksums = bad_sums
    with pytest.raises(UpstreamError, match="do not match their SHA256SUMS"):
        await catalog_presets.fetch_presets()


async def test_catalog_decompression_rejects_payload_over_limit(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    compressed = gzip.compress(b"x" * 1024)
    monkeypatch.setattr(catalog_mod, "MAX_CATALOG_UNCOMPRESSED_BYTES", 100)
    monkeypatch.setattr(
        catalog_mod,
        "CATALOG_URL",
        "https://catalog.test/catalog.jsonl.gz",
    )
    transport = _catalog_transport(compressed)
    original_async_client = httpx2.AsyncClient

    def mock_client(*args: Any, **kwargs: Any) -> httpx2.AsyncClient:
        kwargs["transport"] = transport
        return original_async_client(*args, **kwargs)

    monkeypatch.setattr(staging, "create_client", mock_client)
    with pytest.raises(UpstreamError, match="decompressed size limit"):
        await staging.download(tmp_path / "catalog.jsonl", CatalogSyncStats())


async def test_replace_catalog_persists_entries_field_for_field(
    db_session: AsyncSession, tmp_path: Path, *, app_config: Settings
) -> None:
    """A downloaded catalog lands in the database with nothing renamed."""
    stats = CatalogSyncStats()

    source = tmp_path / "catalog.jsonl"
    stage = tmp_path / "catalog.sqlite"
    source.write_bytes(catalog_jsonl(catalog_payload()))
    await staging.prepare(source, stage, app_config=app_config)
    await staging.replace(db_session, stage, utc_now(), stats)
    await db_session.commit()

    assert stats.items == 2
    assert stats.shows == 1
    assert stats.movies == 1
    assert stats.seasons == 2

    stored = (await db_session.exec(select(CatalogItem))).all()
    by_type = {item.media_type: item for item in stored}
    assert set(by_type) == {MediaType.MOVIE, MediaType.SHOW}

    show = by_type[MediaType.SHOW]
    assert show.title == "Breaking Bad"
    assert show.tmdb_id == 1396
    assert show.tvdb_id == 81189
    assert show.imdb_id == "tt0903747"
    assert show.youtube_id_overturedb == "3U6PSWyv5sc"
    assert show.youtube_id_themerrdb == "secondary12"
    assert show.id is not None

    seasons = await CatalogRepository(db_session).list_seasons(show.id)
    assert [season.season_num for season in seasons] == [0, 1]


BOTH = (ThemeRunSource.OVERTUREDB, ThemeRunSource.THEMERRDB)


def test_catalog_index_youtube_id_prefers_primary_and_falls_back() -> None:
    item1 = MediaItem(id=1, media_type=MediaType.MOVIE, title="Item 1")
    item2 = MediaItem(id=2, media_type=MediaType.MOVIE, title="Item 2")
    item3 = MediaItem(id=3, media_type=MediaType.MOVIE, title="Item 3")

    p1 = CatalogItem(
        id=10,
        media_type=MediaType.MOVIE,
        youtube_id_overturedb="primary_123",
        youtube_id_themerrdb="secondary12",
    )
    p2 = CatalogItem(
        id=20,
        media_type=MediaType.MOVIE,
        youtube_id_overturedb=None,
        youtube_id_themerrdb="secondary12",
    )
    p3 = CatalogItem(
        id=30,
        media_type=MediaType.MOVIE,
        youtube_id_overturedb=None,
        youtube_id_themerrdb=None,
    )

    index = CatalogIndex(items={1: p1, 2: p2, 3: p3}, season_posters={})

    for item, overturedb, themerrdb in (
        (item1, "primary_123", "secondary12"),
        (item2, None, "secondary12"),
        (item3, None, None),
    ):
        assert index.theme(item, [ThemeRunSource.OVERTUREDB]).value == overturedb
        assert index.theme(item, [ThemeRunSource.THEMERRDB]).value == themerrdb
        # The first source holding an ID wins.
        assert index.theme(item, BOTH).value == (overturedb or themerrdb)
    assert (
        index.theme(
            MediaItem(id=4, media_type=MediaType.MOVIE, title="Missing"), BOTH
        ).value
        is None
    )


async def test_default_catalog_url_targets_schema_version_directory_and_checksums() -> (
    None
):
    assert catalog_mod.CATALOG_URL.endswith(f"/v{SCHEMA_VERSION}/catalog.jsonl.gz")
    digest = "a" * 64
    transport = RecordingMockTransport(
        lambda _request: httpx2.Response(
            200, content=f"{digest}  catalog.jsonl.gz\n".encode()
        )
    )
    async with httpx2.AsyncClient(transport=transport) as client:
        assert (
            await catalog_mod.fetch_expected_sha256(client, catalog_mod.CATALOG_URL)
            == digest
        )
    assert transport.requests[0].url.path.endswith(f"/v{SCHEMA_VERSION}/SHA256SUMS")


@pytest.mark.parametrize(
    ("payload", "message"),
    [(b"not gzip at all", "complete gzip"), (b"x" * 2000, "compressed size limit")],
)
async def test_a_catalog_that_cannot_be_unpacked_is_refused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, payload: bytes, message: str
) -> None:
    monkeypatch.setattr(catalog_mod, "MAX_CATALOG_COMPRESSED_BYTES", 1000)
    monkeypatch.setattr(
        catalog_mod, "CATALOG_URL", "https://catalog.test/catalog.jsonl.gz"
    )
    transport = _catalog_transport(payload)

    def create_client(**_options: object) -> httpx2.AsyncClient:
        return httpx2.AsyncClient(transport=transport)

    monkeypatch.setattr(staging, "create_client", create_client)
    with pytest.raises(UpstreamError, match=message):
        await staging.download(tmp_path / "catalog.jsonl", CatalogSyncStats())


async def test_a_verified_bundle_overture_cannot_read_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    payload = b"not presets"
    sums = f"{sha256_digest(payload)}  presets.json\n".encode()
    transport = httpx2.MockTransport(
        lambda request: httpx2.Response(
            200,
            content=sums if request.url.path.endswith("/SHA256SUMS") else payload,
        )
    )

    def create_client(**_options: object) -> httpx2.AsyncClient:
        return httpx2.AsyncClient(transport=transport)

    monkeypatch.setattr(catalog_presets, "create_client", create_client)
    with pytest.raises(UpstreamError):
        await catalog_presets.fetch_presets()


async def test_a_catalog_naming_a_title_twice_is_refused(
    tmp_path: Path, app_config: Settings
) -> None:
    payload = catalog_payload()
    payload["entries"].append({**payload["entries"][1], "title": "Again"})
    path = tmp_path / "catalog.jsonl"
    path.write_bytes(catalog_jsonl(payload))

    with pytest.raises(UpstreamError, match="Duplicate catalog identity"):
        await staging.prepare(path, tmp_path / "stage.sqlite", app_config=app_config)


async def test_a_disabled_catalog_offers_nothing(db_session: AsyncSession) -> None:
    item = MediaItem(title="Show", media_type=MediaType.SHOW, tmdb_id=1396)
    await disable_catalog(db_session)

    assert await get_art_candidates(db_session, item, ArtType.POSTER) == []
    assert not (await sources_for(db_session, item, [])).found


def test_a_collection_is_offered_its_background_and_told_what_no_catalog_has() -> None:
    row = stored_collection(id=1, tmdb_collection_id=10)
    index = CatalogIndex(
        items={},
        season_posters={},
        collections={
            10: CatalogCollection(
                tmdb_id=10, title="Saga", background_url="https://images.test/bg.jpg"
            )
        },
        collection_posters={1: ()},
    )

    assert index.collection_art(row, ArtType.BACKGROUND).value == (
        "https://images.test/bg.jpg"
    )
    asked = index.theme(row, [ThemeRunSource.YOUTUBE_SEARCH])
    assert asked.notes == (
        "Collection themes require an OvertureDB or ThemerrDB source",
    )
