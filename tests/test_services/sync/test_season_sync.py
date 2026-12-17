"""Coverage for season upsert/reconciliation logic."""

lazy from collections.abc import Mapping
lazy from typing import Any

lazy import pytest
lazy from sqlmodel import col, select
lazy from sqlmodel.ext.asyncio.session import AsyncSession

lazy from overture.db.ledger import select_art
lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.models.season import Season
lazy from overture.domain import ArtType, MediaType
lazy from overture.media_servers.adapters import ServerSeason, image_version
lazy from overture.repositories.copies import CopyRepository
lazy from overture.services.sync import season_sync as module
lazy from overture.utils.art_urls import PublicArtUrl
lazy from tests.helpers.factories import (
    MediaItemFactory,
    SeasonFactory,
)


def _patch_apply_provider_art_url(
    monkeypatch: pytest.MonkeyPatch,
) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []

    def fake_apply(
        owner: MediaItem | Season,
        art_type: ArtType,
        url_val: str | None,
        _resolved: Mapping[str, str],
        *,
        only_missing: bool,
    ) -> bool:
        calls.append(
            {
                "owner": owner,
                "art_type": art_type,
                "url_val": url_val,
                "only_missing": only_missing,
            }
        )
        if url_val:
            select_art(owner, art_type.server_asset, PublicArtUrl(url_val))
            return True
        return False

    monkeypatch.setattr(module, "apply_provider_art_url", fake_apply)
    return calls


async def test_returns_immediately_when_item_has_no_id(
    db_session: AsyncSession,
    media_item_factory: MediaItemFactory,
) -> None:
    item = media_item_factory(id=None)
    # Deliberately do not persist, so item.id stays None.

    await module.upsert_seasons(
        db_session,
        item,
        [ServerSeason(num=1)],
        {},
        server_id=1,
        lead=True,
        only_missing_art=False,
    )

    assert (await db_session.exec(select(module.Season))).all() == []


async def test_creates_new_seasons_and_applies_art_urls_without_filesystem_io(
    db_session: AsyncSession,
    media_item_factory: MediaItemFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    item = media_item_factory(
        id=None,
        media_type=MediaType.SHOW,
        folder_path="/media/Show One",
        server_item_id="show-1",
        library_id="1:lib-1",
    )
    db_session.add(item)
    await db_session.commit()

    art_url_calls = _patch_apply_provider_art_url(monkeypatch)

    season_data: list[ServerSeason] = [
        ServerSeason(
            num=0,
            title=None,
            episode_count=2,
            poster_url="https://example.test/specials.jpg",
            server_item_id="srv-special",
        ),
        ServerSeason(num=1, title=None, episode_count=5, poster_url=None),
    ]

    await module.upsert_seasons(
        db_session,
        item,
        season_data,
        {},
        server_id=1,
        lead=True,
        only_missing_art=False,
    )

    seasons = (
        await db_session.exec(
            select(module.Season).where(module.Season.media_item_id == item.id)
        )
    ).all()
    by_num = {s.season_num: s for s in seasons}

    assert by_num[0].title == "Specials"
    assert by_num[0].episode_count == 2
    assert by_num[0].folder_path is None
    copies = await CopyRepository(db_session).season_copies(by_num[0].id or 0)
    assert copies == {1: "srv-special"}
    # The copy names the poster its server shows by a version, not its link.
    (special,) = (
        await CopyRepository(db_session).season_copies_on([by_num[0].id or 0], 1)
    ).values()
    assert special.poster_version == image_version("https://example.test/specials.jpg")
    assert special.poster_version != "https://example.test/specials.jpg"

    assert by_num[1].title == "Season 1"
    assert by_num[1].episode_count == 5
    assert by_num[1].folder_path is None

    assert len(art_url_calls) == 2


@pytest.mark.parametrize("server_item_id", ["new-season-id", None])
async def test_updates_existing_season_without_reprobing_when_path_still_relative(
    db_session: AsyncSession,
    media_item_factory: MediaItemFactory,
    season_factory: SeasonFactory,
    monkeypatch: pytest.MonkeyPatch,
    server_item_id: str | None,
) -> None:
    item = media_item_factory(
        id=None,
        media_type=MediaType.SHOW,
        folder_path="/media/Show Two",
        server_item_id="show-2",
        library_id="1:lib-1",
    )
    db_session.add(item)
    await db_session.commit()

    existing = season_factory(
        id=None,
        media_item_id=item.id,
        season_num=1,
        title="Old Title",
        episode_count=1,
        folder_path="/media/Show Two/Season 01",
        server_item_id="old-season-id",
    )
    db_session.add(existing)
    await db_session.commit()

    _patch_apply_provider_art_url(monkeypatch)

    await module.upsert_seasons(
        db_session,
        item,
        [
            ServerSeason(
                num=1, title="New Title", episode_count=9, server_item_id=server_item_id
            )
        ],
        {},
        server_id=1,
        lead=True,
        only_missing_art=True,
    )

    await db_session.refresh(existing)
    assert existing.title == "New Title"
    assert existing.episode_count == 9
    copies = await CopyRepository(db_session).season_copies(existing.id or 0)
    assert copies.get(1) == server_item_id


async def test_leaves_folder_inspection_to_detached_refresh(
    db_session: AsyncSession,
    media_item_factory: MediaItemFactory,
    season_factory: SeasonFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    item = media_item_factory(
        id=None,
        media_type=MediaType.SHOW,
        folder_path="/media/Show Three",
        server_item_id="show-3",
        library_id="1:lib-1",
    )
    db_session.add(item)
    await db_session.commit()

    existing = season_factory(
        id=None,
        media_item_id=item.id,
        season_num=1,
        title="Old",
        episode_count=1,
        folder_path="/completely/different/path",
    )
    db_session.add(existing)
    await db_session.commit()

    _patch_apply_provider_art_url(monkeypatch)

    await module.upsert_seasons(
        db_session,
        item,
        [ServerSeason(num=1, episode_count=3)],
        {},
        server_id=1,
        lead=True,
        only_missing_art=False,
    )

    await db_session.refresh(existing)
    assert existing.folder_path == "/completely/different/path"


async def test_seasons_missing_from_new_data_are_zeroed_out(
    db_session: AsyncSession,
    media_item_factory: MediaItemFactory,
    season_factory: SeasonFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    item = media_item_factory(
        id=None,
        media_type=MediaType.SHOW,
        folder_path="/media/Show Five",
        server_item_id="show-5",
        library_id="1:lib-1",
    )
    db_session.add(item)
    await db_session.commit()

    stale = season_factory(
        id=None,
        media_item_id=item.id,
        season_num=2,
        title="Season 2",
        episode_count=7,
        folder_path="/media/Show Five/Season 02",
    )
    db_session.add(stale)
    await db_session.commit()

    _patch_apply_provider_art_url(monkeypatch)

    # Sync payload omits season 2.
    await module.upsert_seasons(
        db_session,
        item,
        [ServerSeason(num=1, episode_count=4)],
        {},
        server_id=1,
        lead=True,
        only_missing_art=False,
    )

    await db_session.refresh(stale)
    assert stale.episode_count == 0


async def test_another_server_adds_seasons_without_describing_the_leads(
    db_session: AsyncSession,
    media_item_factory: MediaItemFactory,
    season_factory: SeasonFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db_session.add(media_item_factory(id=1, media_type=MediaType.SHOW))
    db_session.add(season_factory(title="The First", episode_count=5))
    await db_session.commit()
    item = await db_session.get_one(MediaItem, 1)
    art_url_calls = _patch_apply_provider_art_url(monkeypatch)

    await module.upsert_seasons(
        db_session,
        item,
        [
            ServerSeason(num=1, title="Season One", episode_count=3),
            ServerSeason(num=2, title="Season Two", episode_count=4),
        ],
        {},
        server_id=1,
        lead=False,
        only_missing_art=False,
    )
    await db_session.commit()

    seasons = await db_session.exec(select(Season).order_by(col(Season.season_num)))
    assert [(row.title, row.episode_count) for row in seasons.all()] == [
        ("The First", 5),
        ("Season Two", 4),
    ]
    assert art_url_calls == []
