"""Requesting the titles a collection's lists hold and the library lacks."""

lazy from unittest.mock import AsyncMock

lazy import pytest
lazy from sqlmodel import select

lazy from overture.db.models.media_item import MediaItem
lazy from overture.domain import MediaType
lazy from overture.integrations.arr import ArrRequest, ArrTitle
lazy from overture.integrations.tmdb_wire import DetailsAnswer
lazy from overture.schemas.collections import (
    CollectionRequest,
    CollectionRequestResult,
    CollectionRequestTitle,
)
lazy from overture.services.collections.arr_requests import library_root_folder
lazy from overture.utils.errors import InvalidRequestError, UpstreamError
lazy from tests.helpers.collection_fakes import Manager
lazy from tests.helpers.collection_helpers import library_rule, titles
lazy from tests.helpers.collection_workflows import POPULAR, save, save_settings


def _title(tmdb_id: int, path: str | None, *, tvdb_id: int | None = None) -> ArrTitle:
    return ArrTitle(
        id=tmdb_id,
        tmdb_id=tmdb_id,
        tvdb_id=tvdb_id,
        imdb_id=None,
        tags=frozenset(),
        path=path,
    )


def test_the_folder_holding_most_of_the_library_wins() -> None:
    titles = [
        _title(1, "/data/kids/Toy Story (1995)"),
        _title(2, "/data/kids/Cars (2006)"),
        _title(3, "/data/movies/Heat (1995)"),
        # Not in the library, so it does not count.
        _title(4, "/data/movies/Alien (1979)"),
        _title(5, "/data/movies/Ran (1985)"),
    ]
    folders = ["/data/movies/", "/data/kids/"]
    assert (
        library_root_folder(folders, titles, {1, 2, 3}, MediaType.MOVIE)
        == "/data/kids/"
    )


@pytest.mark.parametrize(
    ("folders", "path", "expected"),
    [
        # The deepest folder holding the path, not one that only shares its start.
        (["/data", "/data/4k"], "/data/4k/Dune (2021)", "/data/4k"),
        (["/data/movies"], "/data/movies-old/Dune (2021)", None),
        # Windows paths, in any case.
        (
            ["D:\\Media\\Movies\\"],
            "d:\\media\\movies\\Dune (2021)",
            "D:\\Media\\Movies\\",
        ),
    ],
)
def test_a_title_belongs_to_the_folder_its_path_lies_in(
    folders: list[str], path: str, expected: str | None
) -> None:
    assert (
        library_root_folder(folders, [_title(1, path)], {1}, MediaType.MOVIE)
        == expected
    )


def test_shows_are_matched_by_their_tvdb_id() -> None:
    titles = [_title(1, "/tv/Severance", tvdb_id=371980)]
    assert library_root_folder(["/tv"], titles, {371980}, MediaType.SHOW) == "/tv"
    assert library_root_folder(["/tv"], titles, {1}, MediaType.SHOW) is None


def test_no_folder_without_a_library_title_in_radarr() -> None:
    titles = [_title(1, None), _title(2, "/data/movies/Heat (1995)")]
    assert library_root_folder(["/data/movies"], titles, {1}, MediaType.MOVIE) is None


async def test_shows_are_requested_by_tvdb_id_and_failures_leave_the_rest(
    manager: Manager, monkeypatch: pytest.MonkeyPatch
) -> None:
    """TMDB knows no TVDB ID of one show and fails on another; Sonarr refuses one."""
    detail = await save(manager, library_rule(titles(11), "1:shows"))
    async with manager.database.write_session() as session:
        show = (
            await session.exec(
                select(MediaItem).where(MediaItem.media_type == MediaType.SHOW)
            )
        ).one()
        show.tvdb_id = 7011
        session.add(show)
    sonarr = manager.sonarr
    sonarr.held = [_title(11, "/data/kids/Anime Series", tvdb_id=7011)]

    async def request(*tmdb_ids: int) -> CollectionRequestResult:
        return await manager.service.arr.request_missing(
            detail.id,
            CollectionRequest(
                titles=[
                    CollectionRequestTitle(tmdb_id=tmdb_id, media_type=MediaType.SHOW)
                    for tmdb_id in tmdb_ids
                ]
            ),
        )

    # Only a show to add needs the profile Sonarr adds it with.
    assert (await request(11)).present == 1
    with pytest.raises(InvalidRequestError, match="Sonarr quality profile"):
        await request(2)

    await save_settings(manager, sonarr_quality_profile_id=4, sonarr_search=True)
    details, add = manager.tmdb.get_details, sonarr.add

    async def get_details(media_type: MediaType, tmdb_id: int) -> DetailsAnswer | None:
        if tmdb_id == 5:
            raise UpstreamError("Could not reach TMDB")
        return await details(media_type, tmdb_id) if tmdb_id != 4 else None

    async def refusing(external_id: int, request: ArrRequest) -> None:
        if external_id == 7003:
            raise UpstreamError("Sonarr refused the request (HTTP 400)")
        await add(external_id, request)

    monkeypatch.setattr(manager.tmdb, "get_details", get_details)
    monkeypatch.setattr(sonarr, "add", refusing)

    result = await request(11, 2, 3, 4, 5)

    assert (result.present, result.requested) == (1, 1)
    assert sonarr.added == [
        (
            7002,
            ArrRequest("/data/kids/", quality_profile_id=4, search=True, tag_ids=(77,)),
        )
    ]
    assert result.errors == [
        "TMDB 3: Sonarr refused the request (HTTP 400)",
        "TMDB 4 has no TVDB ID for Sonarr",
        "TMDB 5: Could not reach TMDB",
    ]


async def test_a_title_tmdb_no_longer_knows_is_not_listed_as_missing(
    manager: Manager, monkeypatch: pytest.MonkeyPatch
) -> None:
    detail = await save(manager, library_rule(POPULAR))
    monkeypatch.setattr(manager.tmdb, "get_details", AsyncMock(return_value=None))

    assert (await manager.service.arr.missing(detail.id)).titles == []


async def test_the_first_hundred_missing_titles_are_listed(manager: Manager) -> None:
    detail = await save(manager, library_rule(titles(*range(100, 201))))

    missing = await manager.service.arr.missing(detail.id)

    assert missing.truncated
    assert [title.tmdb_id for title in missing.titles] == list(range(100, 200))
