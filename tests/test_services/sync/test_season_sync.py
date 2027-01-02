"""Recording the seasons a server lists of a show."""

lazy from collections.abc import Mapping

lazy import pytest

lazy from overture.db.ledger import read_asset
lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.models.media_item_copy import SeasonCopy
lazy from overture.db.models.season import Season
lazy from overture.domain import MediaType, ServerAsset
lazy from overture.media_servers.adapters import ServerSeason, image_version
lazy from overture.services.sync.season_sync import record_seasons
lazy from overture.utils.art_urls import PublicArtUrl
lazy from tests.helpers.factories import make_season
lazy from tests.helpers.media_servers import make_item

POSTER = PublicArtUrl("https://example.test/poster.jpg")


def show(*seasons: Season) -> MediaItem:
    item = make_item(media_type=MediaType.SHOW)
    item.seasons = list(seasons)
    return item


def held(number: int = 1, *, on: Mapping[int, str] | None = None) -> Season:
    """A season the show has, with its ID on each server of *on*."""
    return make_season(
        id=number,
        season_num=number,
        title=f"Held {number}",
        episode_count=7,
        folder_path="/other/folder",
        copies=[
            SeasonCopy(season_id=number, server_id=server_id, server_item_id=listed)
            for server_id, listed in (on or {}).items()
        ],
    )


def record(item: MediaItem, *listed: ServerSeason, lead: bool = True) -> None:
    record_seasons(
        item,
        list(listed),
        {POSTER: POSTER},
        server_id=1,
        lead=lead,
        only_missing_art=True,
    )


def shown(item: MediaItem) -> list[tuple[int, str | None, int]]:
    return [(row.season_num, row.title, row.episode_count) for row in item.seasons]


def test_a_season_the_title_lacks_is_added_as_the_server_lists_it() -> None:
    item = show()

    record(
        item,
        ServerSeason(
            num=0, episode_count=2, poster_url=POSTER, server_item_id="special"
        ),
        ServerSeason(num=1, episode_count=5),
    )

    assert shown(item) == [(0, "Specials", 2), (1, "Season 1", 5)]
    specials, first = item.seasons
    # The copy names the poster its server shows by a version, not its link.
    [copy] = specials.copies
    assert (copy.server_id, copy.server_item_id) == (1, "special")
    assert copy.poster_version == image_version(POSTER) != POSTER
    assert first.copies == []
    assert [
        read_asset(season, ServerAsset.SEASON_POSTER).url for season in item.seasons
    ] == [POSTER, None]


def test_the_lead_server_describes_a_season_and_leaves_its_folder_alone() -> None:
    item = show(held(1), held(2))

    record(item, ServerSeason(num=1, title="New", episode_count=9))

    # One it does not list has no files there.
    assert shown(item) == [(1, "New", 9), (2, "Held 2", 0)]
    assert {season.folder_path for season in item.seasons} == {"/other/folder"}


def test_another_server_adds_seasons_without_describing_the_leads() -> None:
    item = show(held(1))

    record(
        item,
        ServerSeason(num=1, title="Other", episode_count=3, poster_url=POSTER),
        ServerSeason(num=2, title="Season Two", episode_count=4, poster_url=POSTER),
        lead=False,
    )

    assert shown(item) == [(1, "Held 1", 7), (2, "Season Two", 4)]
    assert not any(
        read_asset(season, ServerAsset.SEASON_POSTER).url for season in item.seasons
    )


@pytest.mark.parametrize("lead", [True, False])
@pytest.mark.parametrize(
    ("listed", "ids"),
    [
        ([ServerSeason(num=1, server_item_id="new")], {1: "new", 2: "theirs"}),
        # Listed without an ID, or not at all: the server holds no such season.
        ([ServerSeason(num=1)], {2: "theirs"}),
        ([], {2: "theirs"}),
    ],
)
def test_a_season_keeps_each_servers_own_id_of_it(
    listed: list[ServerSeason], ids: dict[int, str], *, lead: bool
) -> None:
    season = held(1, on={1: "old", 2: "theirs"})

    record(show(season), *listed, lead=lead)

    assert {copy.server_id: copy.server_item_id for copy in season.copies} == ids
