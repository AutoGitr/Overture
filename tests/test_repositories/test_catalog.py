"""Coverage for resolving local media items to their OvertureDB rows."""

lazy from sqlmodel.ext.asyncio.session import AsyncSession

lazy from overture.domain import ArtType, MediaType
lazy from overture.repositories.catalog import CatalogRepository
lazy from overture.services.catalog.index import CatalogIndex
lazy from overture.services.catalog.lookup import get_art_candidates, sources_for
lazy from tests.helpers.asset_run_helpers import enable_catalog
lazy from tests.helpers.factories import CatalogItemFactory, MediaItemFactory
lazy from tests.helpers.runtime_helpers import row_id


async def test_lookup_prefers_tmdb_for_shows_and_movies(
    db_session: AsyncSession,
    media_item_factory: MediaItemFactory,
    catalog_item_factory: CatalogItemFactory,
) -> None:
    """Shows and movies alike are identified by TMDB first, then TVDB."""
    show = media_item_factory(
        id=None,
        media_type=MediaType.SHOW,
        title="Show",
        server_item_id="show",
        tmdb_id=100,
        tvdb_id=200,
    )
    movie = media_item_factory(
        id=None,
        title="Movie",
        server_item_id="movie",
        tmdb_id=300,
        tvdb_id=400,
    )
    db_session.add_all([show, movie])
    db_session.add_all(
        [
            catalog_item_factory(
                id=None, media_type=MediaType.SHOW, tmdb_id=100, title="by tmdb"
            ),
            catalog_item_factory(
                id=None, media_type=MediaType.SHOW, tvdb_id=200, title="by tvdb"
            ),
            catalog_item_factory(id=None, tmdb_id=300, title="by tmdb"),
            catalog_item_factory(id=None, tvdb_id=400, title="by tvdb"),
        ]
    )
    await db_session.commit()

    matched = await CatalogRepository(db_session).match_items([show, movie])

    assert [entry and entry.title for entry in matched] == ["by tmdb", "by tmdb"]


async def test_items_without_a_catalog_row_are_absent_from_the_result(
    db_session: AsyncSession,
    media_item_factory: MediaItemFactory,
) -> None:
    item = media_item_factory(id=None, server_item_id="unknown", tmdb_id=999)
    db_session.add(item)
    await db_session.commit()

    matched = await CatalogRepository(db_session).match_items([item])

    assert matched == [None]


async def test_an_id_of_one_media_type_never_matches_the_other(
    db_session: AsyncSession,
    media_item_factory: MediaItemFactory,
    catalog_item_factory: CatalogItemFactory,
) -> None:
    movie = media_item_factory(id=None, server_item_id="movie", tmdb_id=42)
    db_session.add(movie)
    db_session.add(catalog_item_factory(id=None, media_type=MediaType.SHOW, tmdb_id=42))
    await db_session.commit()

    matched = await CatalogRepository(db_session).match_items([movie])

    assert matched == [None]


async def test_an_entry_found_by_a_later_id_gives_no_art_to_another_title(
    db_session: AsyncSession,
    media_item_factory: MediaItemFactory,
    catalog_item_factory: CatalogItemFactory,
) -> None:
    # The server gave The Matrix another film's IMDb ID.
    mislabelled = media_item_factory(
        id=None, server_item_id="a", tmdb_id=603, imdb_id="tt0234215"
    )
    # A wrong IMDb ID beside the right TMDB ID still finds its own entry.
    matched_by_tmdb = media_item_factory(
        id=None, server_item_id="b", tmdb_id=11, imdb_id="tt9999999"
    )
    db_session.add_all([mislabelled, matched_by_tmdb])
    db_session.add_all(
        [
            catalog_item_factory(
                id=None, tmdb_id=604, imdb_id="tt0234215", title="Reloaded"
            ),
            catalog_item_factory(
                id=None, tmdb_id=11, imdb_id="tt0076759", title="Star Wars"
            ),
        ]
    )
    await db_session.commit()
    await enable_catalog(db_session)
    items = [mislabelled, matched_by_tmdb]

    # The library still shows the match, to flag its IDs as mismatching.
    [matched, _] = await CatalogRepository(db_session).match_items(items)
    index = await CatalogIndex.build(db_session, items)
    # A title's own art panel offers none of the other title's either.
    candidates = await get_art_candidates(db_session, mislabelled, ArtType.POSTER)
    sources = await sources_for(db_session, mislabelled, [])

    assert matched is not None
    assert matched.title == "Reloaded"
    assert {item_id: entry.title for item_id, entry in index.items.items()} == {
        row_id(matched_by_tmdb): "Star Wars"
    }
    assert candidates == []
    assert not sources.found


async def test_art_from_outside_the_catalog_is_no_local_copy_of_its_art(
    db_session: AsyncSession, media_item_factory: MediaItemFactory
) -> None:
    link = "https://image.tmdb.org/t/p/original/a.jpg"
    for identity, url in ((1, link), (2, "https://image.tmdb.org/t/p/original/a.svg")):
        db_session.add(
            media_item_factory(
                id=identity, art={"poster": {"url": url, "file_hash": "held"}}
            )
        )
    await db_session.commit()

    found = await CatalogRepository(db_session).local_art(
        collections=False, owner_ids=[1, 2]
    )

    assert found == {1: {link: "held"}}
