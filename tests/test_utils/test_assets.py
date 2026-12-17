"""The names season posters are saved and found under."""

lazy import pytest

lazy from overture.domain import ServerType
lazy from overture.utils.assets import season_poster_candidates


@pytest.mark.parametrize(
    ("server", "season_num", "first"),
    [
        (ServerType.PLEX, 0, "season-specials-poster"),
        (ServerType.JELLYFIN, 0, "season-specials-poster"),
        (ServerType.PLEX, 2, "Season02"),
        (ServerType.JELLYFIN, 2, "poster"),
    ],
)
def test_a_season_poster_is_looked_for_as_its_server_names_it_first(
    server: ServerType, season_num: int, first: str
) -> None:
    assert season_poster_candidates(server, season_num)[0].startswith(f"{first}.")
