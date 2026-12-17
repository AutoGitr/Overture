"""Media-item lookups that only identify a row skip loading its artwork."""

lazy from datetime import UTC, datetime
lazy from pathlib import Path
lazy from typing import Any

lazy import pytest
lazy from sqlalchemy.exc import InvalidRequestError
lazy from sqlmodel.ext.asyncio.session import AsyncSession

lazy from overture.db.ledger import find_asset, place_local, select_art
lazy from overture.db.models.library import Library
lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.models.media_item_copy import MediaItemCopy
lazy from overture.db.models.media_server import MediaServer
lazy from overture.db.models.season import Season
lazy from overture.db.session import Database
lazy from overture.domain import (
    CREDIT_KINDS,
    ArtType,
    MediaType,
    ServerAsset,
    ServerType,
    TermKind,
)
lazy from overture.repositories.copies import CopyRepository
lazy from overture.repositories.media_items import MediaItemRepository
lazy from overture.utils.art_urls import PublicArtUrl
lazy from overture.utils.time import utc_now
lazy from tests.helpers.factories import (
    MediaItemFactory,
    SeasonFactory,
    file_hash_of,
    seed_asset,
    seed_theme,
)
lazy from tests.helpers.media_servers import TEST_SERVER_ID, served_item
lazy from tests.helpers.runtime_helpers import row_id
lazy from tests.helpers.term_helpers import assign


async def test_a_match_only_lookup_finds_the_row_but_refuses_its_artwork(
    db_session: AsyncSession, database: Database
) -> None:
    item = served_item(
        title="Movie",
        media_type=MediaType.MOVIE,
        folder_path="/media/Movie",
        server_item_id="server-1",
        tmdb_id=603,
    )
    seed_asset(item, ArtType.POSTER, file_hash="hash")
    db_session.add(item)
    await db_session.commit()

    async with database.read_session() as session:
        repo = MediaItemRepository(session)
        found = [
            await repo.find_by_folder_path(
                "/media/Movie/", MediaType.MOVIE, for_update=False
            ),
            await repo.find_by_copy(
                TEST_SERVER_ID, "server-1", MediaType.MOVIE, for_update=False
            ),
            await repo.find_by_external_guids(
                {"tmdb": "603"}, MediaType.MOVIE, for_update=False
            ),
        ]
    async with database.read_session() as session:
        loaded = await MediaItemRepository(session).find_by_folder_path(
            "/media/Movie", MediaType.MOVIE
        )

    assert [row.id if row else None for row in found] == [item.id] * 3
    for row in found:
        assert row is not None
        with pytest.raises(InvalidRequestError):
            find_asset(row, ServerAsset.POSTER)
    assert loaded is not None
    slot = find_asset(loaded, ServerAsset.POSTER)
    assert slot is not None
    assert file_hash_of(slot) == "hash"


@pytest.fixture
async def populated_repository(
    db_session: AsyncSession, tmp_path: Path
) -> MediaItemRepository:
    removed = datetime(2026, 1, 1, tzinfo=UTC)
    db_session.add_all(
        [
            zulu := served_item(
                id=1,
                title="Zulu",
                media_type=MediaType.MOVIE,
                library_id="1:movies",
                folder_path=str(tmp_path / "movies" / "Zulu"),
                server_item_id="one",
                tmdb_id=10,
                tvdb_id=20,
                imdb_id="tt30",
                credits_etag="v1",
            ),
            served_item(
                id=2,
                title="Alpha",
                media_type=MediaType.MOVIE,
                library_id="1:movies",
                folder_path=str(tmp_path / "movies" / "Alpha"),
                server_item_id="two",
                monitored=False,
            ),
            served_item(
                id=3,
                title="Show",
                media_type=MediaType.SHOW,
                library_id="1:shows",
                folder_path=str(tmp_path / "shows" / "Show"),
                server_item_id="three",
                tmdb_id=10,
            ),
            served_item(
                id=4,
                title="Removed",
                media_type=MediaType.MOVIE,
                library_id="1:movies",
                folder_path=str(tmp_path / "movies" / "Zulu"),
                server_item_id="one-before",
                tmdb_id=10,
                server_removed_at=removed,
            ),
            served_item(
                id=5,
                title="No folder",
                media_type=MediaType.MOVIE,
                library_id="1:movies",
                server_item_id="five",
                credits_etag="v2",
            ),
            MediaItem(id=6, title="Unconnected", media_type=MediaType.SHOW, tmdb_id=11),
        ]
    )
    await assign(db_session, zulu, director=["Director", "Co-Director"])
    await db_session.commit()
    return MediaItemRepository(db_session)


async def test_lookup_preference_exclusions_and_provider_priority(
    populated_repository: MediaItemRepository, tmp_path: Path
) -> None:
    repo = populated_repository
    found = await repo.find_by_copy(TEST_SERVER_ID, "one", MediaType.MOVIE)
    assert found is not None
    assert found.id == 1
    assert (
        await repo.find_by_copy(
            TEST_SERVER_ID, "one", MediaType.MOVIE, exclude_item_ids={1}
        )
        is None
    )
    assert await repo.find_by_copy(TEST_SERVER_ID, "one", MediaType.SHOW) is None
    assert await repo.find_by_copy(2, "one", MediaType.MOVIE) is None
    found = await repo.find_by_folder_path(
        str(tmp_path / "movies" / "Zulu"), MediaType.MOVIE, exclude_item_ids={1}
    )
    assert found is not None
    assert found.id == 4
    assert (
        await repo.find_by_external_guids({"tmdb": "invalid"}, MediaType.MOVIE) is None
    )
    found = await repo.find_by_external_guids(
        {"tmdb": "10"}, MediaType.MOVIE, exclude_item_ids={1}
    )
    assert found is not None
    assert found.id == 4
    found = await repo.find_by_external_guids(
        {"tmdb": "10", "imdb": "tt30"}, MediaType.MOVIE, server_id=TEST_SERVER_ID
    )
    assert found is not None
    assert found.id == 1
    # Another server's copy in another folder is another title.
    assert (
        await repo.find_by_external_guids(
            {"tmdb": "10"}, MediaType.MOVIE, server_id=2, folder_path="/elsewhere/Zulu"
        )
        is None
    )


async def test_folder_batch_preserves_requested_spelling_and_prefers_present(
    populated_repository: MediaItemRepository, tmp_path: Path
) -> None:
    repo = populated_repository
    requested = (tmp_path / "movies" / "Zulu").as_posix() + "/"
    found = await repo.by_folder_paths([requested, "/missing"])
    assert {folder: item.id for folder, item in found.items()} == {requested: 1}
    assert await repo.by_folder_paths([]) == {}


async def test_identifier_and_director_maps_filter_and_prefer_present_rows(
    populated_repository: MediaItemRepository,
) -> None:
    repo = populated_repository
    assert await repo.ids_by_tmdb_ids(MediaType.MOVIE, [10, 999]) == {10: 1}
    assert await repo.ids_by_tmdb_ids(MediaType.SHOW, [10, 11]) == {10: 3, 11: 6}
    assert await repo.ids_by_tmdb_ids(MediaType.MOVIE, []) == {}


async def test_run_targets_apply_scope_monitoring_and_id_pagination(
    populated_repository: MediaItemRepository,
) -> None:
    repo = populated_repository
    assert [item.id for item in await repo.list_run_targets()] == [1, 3]
    assert [
        item.id
        for item in await repo.list_run_targets(["1:movies"], include_unmonitored=True)
    ] == [2, 1]
    assert [
        item.id
        for item in await repo.list_run_targets(
            item_ids=[1, 2, 3], include_unmonitored=True, after_id=1, limit=1
        )
    ] == [2]
    assert await repo.list_run_targets(item_ids=[]) == []
    assert [
        item.id
        for item in await repo.list_monitored_with_folder_paths(
            item_ids=[1, 3], after_id=1, limit=1
        )
    ] == [3]
    assert await repo.list_monitored_with_folder_paths(item_ids=[]) == []


async def test_visible_folder_queries_intersect_filters_and_include_unmonitored(
    populated_repository: MediaItemRepository,
) -> None:
    repo = populated_repository
    assert [item.id for item in await repo.list_visible_with_folder_paths()] == [
        1,
        2,
        3,
    ]
    assert [
        item.id
        for item in await repo.list_visible_with_folder_paths(
            media_type=MediaType.MOVIE,
            library_id="1:movies",
            library_ids=["1:movies"],
            item_ids=[1, 2, 3],
            after_id=1,
            limit=1,
        )
    ] == [2]
    assert await repo.list_visible_with_folder_paths(library_ids=[]) == []
    assert await repo.list_visible_with_folder_paths(item_ids=[]) == []
    assert [
        copy.item_id
        for copy in await CopyRepository(repo.session).identities(
            TEST_SERVER_ID, ["1:movies"], after_id=1, limit=1
        )
    ] == [2]
    assert [
        copy.item_id
        for copy in await CopyRepository(repo.session).identities(
            TEST_SERVER_ID, None, after_id=0, limit=10
        )
    ] == [1, 2, 3, 5]
    assert [item.id for item in await repo.list_unconnected_tmdb_shows()] == [6]


async def test_counts_folders_and_visible_lists_respect_removal(
    populated_repository: MediaItemRepository, tmp_path: Path
) -> None:
    repo = populated_repository
    assert [item.id for item in await repo.list_visible(MediaType.MOVIE)] == [
        2,
        5,
        1,
    ]
    assert [item.id for item in await repo.list_visible()] == [2, 5, 1, 3, 6]
    assert sorted(await repo.folder_paths()) == sorted(
        str(tmp_path / area / title)
        for area, title in [
            ("movies", "Zulu"),
            ("movies", "Alpha"),
            ("shows", "Show"),
            ("movies", "Zulu"),
        ]
    )
    assert await repo.item_folders([1, 4, 5, 999]) == [
        (str(tmp_path / "movies" / "Zulu"), "movie")
    ]
    assert await repo.folder_roots() == {
        "movies": [str(tmp_path / "movies")],
        "shows": [str(tmp_path / "shows")],
    }


async def test_stamps_only_update_the_requested_rows(
    populated_repository: MediaItemRepository, db_session: AsyncSession
) -> None:
    repo = populated_repository
    when = datetime(2026, 2, 1, tzinfo=UTC)
    await repo.mark_matched(set(), when)
    await repo.mark_synced([], 1, when)
    await repo.mark_matched({1, 2, 999}, when)
    await repo.mark_synced([1, 3, 999], 1, when)
    await db_session.commit()
    db_session.expire_all()
    rows = {item.id: item for item in await repo.list_visible()}
    assert {key for key, item in rows.items() if item.last_matched_at == when} == {1, 2}
    assert {key for key, item in rows.items() if item.last_synced_at == when} == {1, 3}


async def test_credits_by_version_keeps_each_titles_order(
    populated_repository: MediaItemRepository,
) -> None:
    copies = CopyRepository(populated_repository.session)
    assert await copies.credits_by_version(TEST_SERVER_ID, []) == {}
    assert await copies.credits_by_version(2, ["one"]) == {}
    stored = await copies.credits_by_version(
        TEST_SERVER_ID, ["one", "two", "three", "five", "unknown"]
    )
    none = dict.fromkeys(CREDIT_KINDS, ())
    assert stored == {
        ("one", "v1"): {**none, TermKind.DIRECTOR: ("Director", "Co-Director")},
        ("five", "v2"): none,
    }


async def test_run_targets_keeping_files_hold_a_saved_selection_or_theme_on_disk(
    db_session: AsyncSession, tmp_path: Path
) -> None:
    def movie(identity: int, **fields: Any) -> MediaItem:
        return served_item(
            **{
                "id": identity,
                "title": f"Title {identity}",
                "media_type": MediaType.MOVIE,
                "server_item_id": str(identity),
                "library_id": "1:movies",
                "folder_path": str(tmp_path / str(identity)),
            }
            | fields
        )

    on_disk = movie(1)
    not_on_disk = movie(2)
    unmonitored = movie(3, monitored=False)
    show = movie(4, media_type=MediaType.SHOW, library_id="1:shows")
    season = Season(id=1, media_item_id=4, season_num=1)
    themed = seed_theme(movie(5), "video", file_hash="theme")
    file_without_selection = movie(6)
    # A theme in place is held whether or not anything selects it; art is not.
    theme_without_selection = seed_theme(movie(7), file_hash="theme")
    url = PublicArtUrl("https://cdn.test/p.jpg")
    place_local(season, (ServerAsset.SEASON_POSTER,), folder=True)

    def poster(owner: MediaItem | Season) -> ServerAsset:
        return ServerAsset.SEASON_POSTER if owner is season else ServerAsset.POSTER

    for owner in (on_disk, not_on_disk, unmonitored, season):
        select_art(owner, poster(owner), url)
    for owner in (on_disk, unmonitored, season, file_without_selection):
        seed_asset(owner, poster(owner), file_hash="poster")
    db_session.add_all(
        [
            on_disk,
            not_on_disk,
            unmonitored,
            show,
            season,
            themed,
            file_without_selection,
            theme_without_selection,
        ]
    )
    await db_session.commit()
    repo = MediaItemRepository(db_session)
    art = {ServerAsset.POSTER, ServerAsset.BACKGROUND, ServerAsset.SEASON_POSTER}

    async def keeping(
        *kinds: ServerAsset,
        library_ids: list[str] | None = None,
        include_unmonitored: bool = False,
        after_id: int = 0,
        limit: int = 10,
    ) -> list[int]:
        return await repo.run_target_ids_keeping_files(
            library_ids,
            kinds=kinds or art,
            item_ids=None,
            include_unmonitored=include_unmonitored,
            after_id=after_id,
            limit=limit,
        )

    assert await keeping() == [1, 4]
    assert await keeping(include_unmonitored=True) == [1, 3, 4]
    assert await keeping(library_ids=["1:shows"]) == [4]
    assert await keeping(after_id=1, limit=1) == [4]
    assert await keeping(ServerAsset.POSTER) == [1]
    assert await keeping(ServerAsset.SEASON_POSTER) == [4]
    assert await keeping(ServerAsset.THEME) == [5, 7]


async def test_a_title_another_copy_still_holds_is_not_marked_removed(
    populated_repository: MediaItemRepository,
) -> None:
    session = populated_repository.session
    copies = CopyRepository(session)
    [kept] = await copies.of_item(1)
    session.add(
        MediaServer(
            id=2,
            title="Den",
            server_type=ServerType.JELLYFIN,
            identity="den",
            position=1,
        )
    )
    await session.flush()
    session.add(
        Library(id="2:m", media_type=MediaType.MOVIE, server_id=2, title="Movies")
    )
    await session.flush()
    gone = MediaItemCopy(
        media_item_id=1,
        server_id=2,
        media_type=MediaType.MOVIE,
        server_item_id="again",
        library_id="2:m",
    )
    session.add(gone)
    await session.flush()

    assert await copies.mark_removed([row_id(gone)], datetime.now(UTC)) == []
    assert await copies.mark_removed([row_id(kept)], datetime.now(UTC)) == [1]


async def test_a_season_the_server_dropped_loses_its_copy(
    db_session: AsyncSession,
    media_item_factory: MediaItemFactory,
    season_factory: SeasonFactory,
) -> None:
    db_session.add(media_item_factory(id=1, media_type=MediaType.SHOW))
    db_session.add(season_factory(id=10))
    await db_session.flush()
    copies = CopyRepository(db_session)

    await copies.set_season_copy(10, TEST_SERVER_ID, "s1", "v1")
    await copies.set_season_copy(10, TEST_SERVER_ID, "s2", "v2")
    assert await copies.season_copies(10) == {TEST_SERVER_ID: "s2"}
    await copies.set_season_copy(10, TEST_SERVER_ID, None, None)
    assert await copies.season_copies(10) == {}


async def test_no_identities_and_no_ids_select_nothing(
    db_session: AsyncSession,
) -> None:
    db_session.add_all(
        [
            MediaItem(id=n, title=str(n), media_type=MediaType.MOVIE, tmdb_id=n)
            for n in (1, 2)
        ]
    )
    await db_session.flush()
    repo = MediaItemRepository(db_session)

    assert await repo.visible_ids_by_identity(MediaType.MOVIE, []) == {}
    needing = await repo.titles_needing_tmdb_facts(
        checked_before=utc_now(), library_ids=None, item_ids=[2]
    )
    assert [target.item_id for target in needing] == [2]
