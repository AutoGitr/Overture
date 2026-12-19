"""Mediux Sets over HTTP: listed, shown and applied."""

lazy from pathlib import Path

lazy import pytest
lazy from fastapi.testclient import TestClient
lazy from sqlmodel.ext.asyncio.session import AsyncSession

lazy from overture.config import Settings
lazy from overture.db.session import Database
lazy from overture.domain import MediaType
lazy from overture.main import create_app
lazy from overture.services.auth.credentials import CSRF_COOKIE
lazy from overture.utils.time import utc_now
lazy from tests.helpers.collection_helpers import managing_rule, stored_collection
lazy from tests.helpers.media_servers import served_item
lazy from tests.helpers.mediux import FakeMediux, image, image_url, set_row, set_title
lazy from tests.helpers.runtime_helpers import make_runtime


@pytest.fixture
async def sets_client(
    tmp_path: Path,
    app_config: Settings,
    database: Database,
    db_session: AsyncSession,
    session_token: str,
    auth_headers: dict[str, str],
    csrf_pair: tuple[str, str],
) -> TestClient:
    """A signed-in client of an app holding a movie and an empty collection."""
    db_session.add(
        served_item(id=1, title="Movie", media_type=MediaType.MOVIE, tmdb_id=603)
    )
    db_session.add(
        stored_collection(
            id=1,
            server_item_id="c",
            title="Saga",
            tmdb_collection_id=10,
            last_synced_at=utc_now(),
        )
    )
    await db_session.flush()
    db_session.add(managing_rule(1))
    await db_session.commit()
    mediux = FakeMediux(
        {
            "/movies/tmdb/603": "/movies/603",
            "/movies/603": {"collection": None},
            "/movies/603/sets": [set_row(5)],
            "/movie-set/5": set_row(5, movie=set_title(603, poster=image(1))),
            "/collections/tmdb/10": "/collections/10",
            "/collections/10/sets": [set_row(6)],
            "/collection-set/6": set_row(
                6, collection=set_title(10, poster=image(2), movies=[])
            ),
        }
    )
    runtime = make_runtime(
        config_dir=tmp_path,
        app_config=app_config,
        database=database,
        mediux=mediux.client,
    )
    client = TestClient(create_app(runtime), headers=auth_headers)
    client.cookies.set("overture_token", session_token)
    client.cookies.set(CSRF_COOKIE, csrf_pair[1])
    return client


def test_a_titles_sets_are_listed_shown_and_applied(sets_client: TestClient) -> None:
    listed = sets_client.get("/api/library/items/1/art-sets")
    assert [row["set_id"] for row in listed.json()["sets"]] == [5]
    path = "/api/library/items/1/art-sets/movie/5"
    shown = sets_client.get(path)
    assert [piece["art"]["url"] for piece in shown.json()["pieces"]] == [image_url(1)]
    slots = [piece["slot"] for piece in shown.json()["pieces"]]
    applied = sets_client.post(path, json={"slots": slots})
    assert (applied.status_code, applied.json()) == (200, {"applied": 1, "errors": []})
    assert sets_client.get(path).json()["pieces"][0]["selected"] is True
    assert sets_client.post(path, json={"slots": []}).status_code == 422
    assert sets_client.get("/api/library/items/1/art-sets/show/5").status_code == 404
    assert sets_client.get("/api/library/items/1/art-sets/other/5").status_code == 422


def test_a_collections_sets_are_listed_shown_and_applied(
    sets_client: TestClient,
) -> None:
    listed = sets_client.get("/api/collections/1/art-sets")
    assert [row["kind"] for row in listed.json()["sets"]] == ["collection"]
    path = "/api/collections/1/art-sets/6"
    [piece] = sets_client.get(path).json()["pieces"]
    assert piece["slot"]["collection_id"] == 1
    # The Set has no background for it.
    slot = piece["slot"] | {"art_type": "background"}
    applied = sets_client.post(path, json={"slots": [slot]})
    assert applied.json() == {"applied": 0, "errors": []}
