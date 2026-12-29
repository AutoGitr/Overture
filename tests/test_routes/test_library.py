"""Library and art routes that answer with what their service did."""

lazy from fastapi.testclient import TestClient
lazy from sqlmodel.ext.asyncio.session import AsyncSession

lazy from overture.db.models.media_item import MediaItem
lazy from tests.helpers.media_servers import make_item


async def test_a_removed_title_is_gone(
    authenticated_client: TestClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
) -> None:
    db_session.add(make_item(id=1))
    await db_session.commit()

    response = authenticated_client.post(
        "/api/library/items/removal", headers=auth_headers, json={"item_ids": [1, 9]}
    )

    assert (response.status_code, response.json()) == (200, {"item_ids": [1]})
    db_session.expire_all()
    assert await db_session.get(MediaItem, 1) is None


async def test_removal_options_are_read_for_the_named_items(
    authenticated_client: TestClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
) -> None:
    db_session.add(make_item(id=1))
    await db_session.commit()

    response = authenticated_client.post(
        "/api/assets/removal-options",
        headers=auth_headers,
        json={"asset": "poster", "item_ids": [1]},
    )

    assert response.status_code == 200
    assert response.json()["forget"]["count"] == 0


async def test_an_item_without_art_has_no_file_to_serve(
    authenticated_client: TestClient,
    db_session: AsyncSession,
) -> None:
    db_session.add(make_item(id=1))
    await db_session.commit()

    for item_id in (1, 2):
        image = f"/api/library/items/{item_id}/local-image/poster"

        assert authenticated_client.get(image).status_code == 404
