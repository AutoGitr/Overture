"""Catalog parsing and candidate edge cases."""

lazy import pytest
lazy from sqlmodel import select
lazy from sqlmodel.ext.asyncio.session import AsyncSession

lazy from overture.catalog_contract.contract import (
    IDENTITY_FIELDS,
    entry_identities,
)
lazy from overture.db.models.catalog import StoredEntry
lazy from overture.db.models.media_item import MediaItem
lazy from overture.domain import ArtType, MediaType, ThemeRunSource
lazy from overture.services.catalog import importer
lazy from overture.services.catalog.index import CatalogIndex
lazy from overture.services.catalog.lookup import (
    build_candidate,
    get_art_candidates,
)
lazy from overture.utils.errors import UpstreamError
lazy from tests.helpers.asset_run_helpers import disable_catalog
lazy from tests.helpers.catalog_payloads import (
    catalog_jsonl,
    catalog_payload,
    import_catalog,
)
lazy from tests.helpers.collection_helpers import stored_collection
lazy from tests.helpers.factories import entry_of


def test_catalog_candidate_shapes_source_and_preview() -> None:
    candidate = build_candidate(
        "https://image.tmdb.org/t/p/original/poster.jpg", ArtType.POSTER
    )

    assert candidate is not None
    assert candidate.source == "tmdb"
    assert candidate.url.endswith("/poster.jpg")
    assert candidate.preview_url == "https://image.tmdb.org/t/p/w342/poster.jpg"
    assert build_candidate(None, ArtType.POSTER) is None


async def test_replace_catalog_persists_entries_field_for_field(
    db_session: AsyncSession,
) -> None:
    """A downloaded catalog lands in the database with nothing renamed."""
    payload = catalog_payload()
    stats = await import_catalog(db_session, payload)

    assert stats.items == 2
    assert stats.shows == 1
    assert stats.movies == 1
    assert stats.seasons == 2

    stored = (await db_session.exec(select(StoredEntry))).all()
    assert [row.entry for row in stored] == payload["entries"]
    assert [entry_identities(row.entry) for row in stored] == [
        [
            (row.media_type, name, value)
            for name in IDENTITY_FIELDS
            if (value := getattr(row, name)) is not None
        ]
        for row in stored
    ]


async def test_a_catalog_published_empty_leaves_nothing_stored(
    db_session: AsyncSession,
) -> None:
    await import_catalog(db_session, catalog_payload())

    stats = await import_catalog(db_session, {**catalog_payload(), "entries": []})

    assert stats.entries == 0
    assert (await db_session.exec(select(StoredEntry))).all() == []


BOTH = (ThemeRunSource.OVERTUREDB, ThemeRunSource.THEMERRDB)


def test_catalog_index_youtube_id_prefers_primary_and_falls_back() -> None:
    item1 = MediaItem(id=1, media_type=MediaType.MOVIE, title="Item 1")
    item2 = MediaItem(id=2, media_type=MediaType.MOVIE, title="Item 2")
    item3 = MediaItem(id=3, media_type=MediaType.MOVIE, title="Item 3")

    p1 = entry_of(
        youtube_id_overturedb="primary_123",
        youtube_id_themerrdb="secondary12",
    )
    p2 = entry_of(
        youtube_id_overturedb=None,
        youtube_id_themerrdb="secondary12",
    )
    p3 = entry_of(
        youtube_id_overturedb=None,
        youtube_id_themerrdb=None,
    )

    index = CatalogIndex(items={1: p1, 2: p2, 3: p3})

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


async def test_a_catalog_naming_a_title_twice_is_refused() -> None:
    payload = catalog_payload()
    payload["entries"].append({**payload["entries"][1], "title": "Again"})

    with pytest.raises(UpstreamError, match="Duplicate catalog identity"):
        await importer.read(catalog_jsonl(payload))


async def test_a_disabled_catalog_offers_nothing(db_session: AsyncSession) -> None:
    item = MediaItem(title="Show", media_type=MediaType.SHOW, tmdb_id=1396)
    await disable_catalog(db_session)

    assert await get_art_candidates(db_session, item, ArtType.POSTER) == []


def test_a_collection_is_offered_its_background_and_told_what_no_catalog_has() -> None:
    row = stored_collection(id=1, tmdb_collection_id=10)
    index = CatalogIndex(
        items={},
        collections={
            10: entry_of(
                "collection",
                tmdb_id=10,
                title="Saga",
                background_url="https://images.test/bg.jpg",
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
