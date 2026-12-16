"""Requests go to the root folder where Radarr or Sonarr keep the library's titles."""

lazy import pytest

lazy from overture.domain import MediaType
lazy from overture.integrations.arr import ArrTitle
lazy from overture.services.collections.member_effects import library_root_folder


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
