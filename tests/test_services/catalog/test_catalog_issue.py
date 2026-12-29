"""One entry contributed through a prefilled OvertureDB issue form."""

lazy from urllib.parse import parse_qs, urlsplit

lazy import pytest
lazy from sqlmodel.ext.asyncio.session import AsyncSession

lazy from overture.catalog_contract.contract import Entry, SeasonEntry
lazy from overture.db.ledger import select_art
lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.models.season import Season
lazy from overture.db.session import Database
lazy from overture.domain import (
    CollectionPosterStyle,
    MediaType,
    ServerAsset,
)
lazy from overture.schemas.collection_presets import PresetExport, PresetRefusal
lazy from overture.services.catalog.issue import (
    MAX_ISSUE_URL_LENGTH,
    CatalogIssues,
    contribution_issue,
    preset_issue,
)
lazy from overture.utils.art_urls import PublicArtUrl
lazy from overture.utils.errors import NotFoundError
lazy from tests.helpers.collection_helpers import stored_collection
lazy from tests.helpers.factories import catalog_entry, entry_of, seed_theme

POSTER = "https://image.tmdb.org/t/p/original/poster.jpg"


def _query(url: str | None) -> dict[str, str]:
    assert url is not None
    parsed = urlsplit(url)
    assert f"{parsed.scheme}://{parsed.netloc}{parsed.path}" == (
        "https://github.com/AutoGitr/OvertureDB/issues/new"
    )
    return {key: values[0] for key, values in parse_qs(parsed.query).items()}


async def test_a_show_issue_fills_its_form_with_the_saved_selections(
    db_session: AsyncSession, database: Database
) -> None:
    show = seed_theme(
        MediaItem(
            media_type=MediaType.SHOW,
            title="Show",
            year=2001,
            tmdb_id=99,
            folder_path="/private/show",
        ),
        "abcdefghijk",
    )
    select_art(show, ServerAsset.POSTER, PublicArtUrl(POSTER))
    db_session.add(show)
    await db_session.flush()
    assert show.id is not None
    season = Season(media_item_id=show.id, season_num=1)
    select_art(season, ServerAsset.SEASON_POSTER, PublicArtUrl(POSTER))
    db_session.add(season)
    await db_session.commit()

    issue = await CatalogIssues(database=database).for_item(show.id)

    assert _query(issue.url) == {
        "template": "show.yml",
        "title": "[Show]: Show (2001)",
        "item_title": "Show",
        "year": "2001",
        "tmdb_id": "99",
        "poster_url": POSTER,
        "youtube_id": "abcdefghijk",
        "season_posters": f"1={POSTER}",
    }
    assert issue.notes == []


async def test_an_item_without_selections_has_no_issue(
    db_session: AsyncSession, database: Database
) -> None:
    movie = MediaItem(media_type=MediaType.MOVIE, title="Movie", tmdb_id=12)
    db_session.add(movie)
    await db_session.commit()
    assert movie.id is not None

    issue = await CatalogIssues(database=database).for_item(movie.id)

    assert (issue.url, issue.reason) == (None, "Nothing is selected to contribute")
    with pytest.raises(NotFoundError, match="Item not found"):
        await CatalogIssues(database=database).for_item(movie.id + 1)


async def test_a_collection_issue_needs_its_tmdb_collection(
    db_session: AsyncSession, database: Database
) -> None:
    matched, unmatched = (
        seed_theme(
            stored_collection(
                server_item_id=key,
                media_type=MediaType.MOVIE,
                title="Saga",
                tmdb_collection_id=tmdb_id,
            ),
            "abcdefghijk",
        )
        for key, tmdb_id in (("saga", 10), ("custom", None))
    )
    select_art(
        matched,
        ServerAsset.POSTER,
        PublicArtUrl(POSTER),
        poster_style=CollectionPosterStyle.INDIVIDUAL,
    )
    db_session.add_all([matched, unmatched])
    await db_session.commit()
    assert matched.id is not None
    assert unmatched.id is not None

    query = _query(
        (await CatalogIssues(database=database).for_collection(matched.id)).url
    )
    assert (
        query["template"],
        query["title"],
        query["tmdb_id"],
        query["poster_url_individual"],
        query["youtube_id"],
    ) == ("collection.yml", "[Collection]: Saga", "10", POSTER, "abcdefghijk")
    assert "year" not in query
    assert (
        await CatalogIssues(database=database).for_collection(unmatched.id)
    ).url is None


def test_a_no_theme_draft_asks_for_the_checkbox_a_link_cannot_tick() -> None:
    issue = contribution_issue(
        {
            "media_type": "movie",
            "title": "Silent",
            "year": 1927,
            "tmdb_id": 5,
            "tvdb_id": None,
            "imdb_id": None,
            "poster_url": None,
            "background_url": None,
            "youtube_id_overturedb": None,
            "youtube_id_themerrdb": None,
            "no_theme": True,
        },
        [],
    )

    assert "no_theme" not in _query(issue.url)
    assert issue.notes == ["Tick No theme on the form"]


def test_a_replacement_names_what_it_replaces_for_its_reason() -> None:
    held: Entry = {
        "media_type": "show",
        "title": "Show",
        "year": 2001,
        "tmdb_id": 99,
        "tvdb_id": None,
        "imdb_id": None,
        "poster_url": "https://image.tmdb.org/t/p/original/old.jpg",
        "background_url": "https://image.tmdb.org/t/p/original/back.jpg",
        "youtube_id_overturedb": None,
        "youtube_id_themerrdb": None,
        "seasons": [
            {"season_num": 1, "poster_url": "https://image.tmdb.org/t/p/original/s.jpg"}
        ],
    }
    proposed: Entry = {
        **held,
        "poster_url": POSTER,
        "background_url": None,
        "youtube_id_overturedb": "abcdefghijk",
        "seasons": [{"season_num": 1, "poster_url": POSTER}],
    }

    issue = contribution_issue(proposed, [], current=held)

    # A theme OvertureDB lacks is added, and a field left empty replaces nothing.
    assert "modification_reason" not in _query(issue.url)
    assert issue.notes == [
        (
            "Explain under Reason for modification why it replaces the poster, "
            "season 1 posters OvertureDB holds"
        )
    ]
    assert contribution_issue(held, [], current=held).notes == []


def test_no_theme_replaces_a_theme_and_themerrdbs_own_replaces_none() -> None:
    held = entry_of(
        tmdb_id=1, youtube_id_overturedb="a" * 11, youtube_id_themerrdb="b" * 11
    )
    silent = entry_of(tmdb_id=1, no_theme=True)
    theirs = entry_of(tmdb_id=1, youtube_id_overturedb="b" * 11)

    assert contribution_issue(silent, [], current=held).notes == [
        (
            "Explain under Reason for modification why it replaces the theme "
            "OvertureDB holds"
        ),
        "Tick No theme on the form",
    ]
    assert contribution_issue(theirs, [], current=held).notes == []


def test_a_collection_replacement_names_consistent_poster_before_background() -> None:
    held: Entry = {
        "media_type": "collection",
        "title": "Saga",
        "tmdb_id": 10,
        "poster_url_individual": None,
        "poster_url_matte": "https://image.tmdb.org/t/p/original/old_m.jpg",
        "poster_url_overlay": "https://image.tmdb.org/t/p/original/old_o.jpg",
        "background_url": "https://image.tmdb.org/t/p/original/old_bg.jpg",
        "youtube_id_overturedb": None,
        "youtube_id_themerrdb": None,
    }
    proposed: Entry = {
        **held,
        "poster_url_matte": "https://theposterdb.com/api/assets/668235",
        "poster_url_overlay": "https://theposterdb.com/api/assets/2503",
        "background_url": "https://image.tmdb.org/t/p/original/new_bg.jpg",
    }

    issue = contribution_issue(proposed, [], current=held)

    assert "modification_reason" not in _query(issue.url)
    assert issue.notes == [
        (
            "Explain under Reason for modification why it replaces the matte poster, "
            "overlay poster, background OvertureDB holds"
        )
    ]


def test_a_link_too_long_for_github_leaves_the_season_posters_to_paste() -> None:
    seasons: list[SeasonEntry] = [
        {
            "season_num": number,
            "poster_url": f"https://image.tmdb.org/t/p/original/s{number:03d}"
            "abcdefghijklmnopqrstuvwxyz.jpg",
        }
        for number in range(1, 121)
    ]
    issue = contribution_issue(
        {
            "media_type": "show",
            "title": "Long Running",
            "year": 1989,
            "tmdb_id": 456,
            "tvdb_id": None,
            "imdb_id": None,
            "poster_url": POSTER,
            "background_url": None,
            "seasons": seasons,
            "youtube_id_overturedb": None,
            "youtube_id_themerrdb": None,
        },
        [],
    )

    assert issue.url is not None
    assert len(issue.url) <= MAX_ISSUE_URL_LENGTH
    assert "season_posters" not in _query(issue.url)
    assert _query(issue.url)["poster_url"] == POSTER
    assert any("Season posters" in note for note in issue.notes)


async def test_an_item_in_the_catalog_names_what_its_issue_replaces(
    db_session: AsyncSession, database: Database
) -> None:
    show = seed_theme(
        MediaItem(id=1, media_type=MediaType.SHOW, title="Show", tmdb_id=99),
        "abcdefghijk",
    )
    db_session.add(show)
    db_session.add(
        catalog_entry(
            media_type=MediaType.SHOW,
            tmdb_id=99,
            title="Show",
            youtube_id_overturedb="oldoldoldol",
            seasons={1: POSTER},
        )
    )
    await db_session.commit()

    issue = await CatalogIssues(database=database).for_item(1)

    assert issue.url is not None
    assert any("oldoldoldol" in note or "theme" in note for note in issue.notes)


def test_what_the_contract_refuses_gets_no_issue() -> None:
    nameless: Entry = {
        "media_type": "movie",
        "title": "Nameless",
        "tmdb_id": None,
        "background_url": None,
        "youtube_id_overturedb": None,
        "youtube_id_themerrdb": None,
    }
    issue = contribution_issue(nameless, [], current=None)
    assert issue.url is None
    assert issue.reason


def test_a_preset_nothing_can_be_exported_from_has_no_issue() -> None:
    exported = PresetExport(
        text=None, refused=[PresetRefusal(title="Mine", reason="it is fixed")]
    )
    issue = preset_issue(exported, title="Mine", source=None)
    assert (issue.url, issue.reason) == (None, "Mine: it is fixed")
