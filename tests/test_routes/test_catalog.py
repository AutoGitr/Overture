"""Catalog router sync statuses."""

lazy from fastapi.testclient import TestClient

lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.session import Database
lazy from overture.domain import MediaType
lazy from tests.helpers.asset_run_helpers import enable_catalog
lazy from tests.helpers.collection_helpers import stored_collection
lazy from tests.helpers.factories import catalog_entry


async def test_records_hold_the_catalog_entry(
    authenticated_client: TestClient, database: Database
) -> None:
    async with database.write_session() as session:
        session.add(
            stored_collection(
                id=4,
                server_item_id="saga",
                media_type=MediaType.MOVIE,
                title="Saga",
                tmdb_collection_id=10,
            )
        )
        session.add(catalog_entry("collection", tmdb_id=10, title="Saga Collection"))
        session.add(catalog_entry(media_type=MediaType.SHOW, tvdb_id=77, title="Show"))
        session.add(
            MediaItem(id=5, media_type=MediaType.SHOW, title="Show", tvdb_id=77)
        )
        session.add(MediaItem(id=6, media_type=MediaType.MOVIE, title="Unlisted"))
        await enable_catalog(session)

    collection = authenticated_client.get("/api/collections/4/record")
    show = authenticated_client.get("/api/library/items/5/record")
    movie = authenticated_client.get("/api/library/items/6/record")

    assert collection.json()["catalog"]["title"] == "Saga Collection"
    assert show.json()["catalog"]["title"] == "Show"
    assert movie.json()["catalog"] is None
    # Drafts of the entry are saved under the name the title reports.
    title = authenticated_client.get("/api/library/items/5")
    assert title.json()["catalog_entry_key"] == "tvdb-77"
