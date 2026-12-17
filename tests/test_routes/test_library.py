"""Library and art routes that answer with what their service did."""

lazy from fastapi.testclient import TestClient
lazy from sqlmodel.ext.asyncio.session import AsyncSession

lazy from overture.db.models.media_item import MediaItem
lazy from tests.helpers.factories import MediaItemFactory


async def test_a_deleted_item_is_gone(
    authenticated_client: TestClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
    media_item_factory: MediaItemFactory,
) -> None:
    db_session.add(media_item_factory(id=1))
    await db_session.commit()

    response = authenticated_client.delete("/api/library/items/1", headers=auth_headers)

    assert (response.status_code, response.json()) == (200, {"status": "deleted"})
    db_session.expire_all()
    assert await db_session.get(MediaItem, 1) is None


async def test_removal_options_are_read_for_the_named_items(
    authenticated_client: TestClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
    media_item_factory: MediaItemFactory,
) -> None:
    db_session.add(media_item_factory(id=1))
    await db_session.commit()

    response = authenticated_client.post(
        "/api/art/removal-options",
        headers=auth_headers,
        json={"asset": "poster", "item_ids": [1]},
    )

    assert response.status_code == 200
    assert response.json()["forget"]["count"] == 0
