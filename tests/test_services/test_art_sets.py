"""A Mediux Set fills every slot it has art for, as if each had been chosen."""

lazy from dataclasses import dataclass
lazy from typing import Any, override

lazy import pytest
lazy from sqlmodel.ext.asyncio.session import AsyncSession

lazy from overture.db.models.collection_rule import CollectionRule
lazy from overture.db.models.media_collection import (
    MediaCollection,
    MediaCollectionMember,
)
lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.models.season import Season
lazy from overture.db.models.settings import AppSettings
lazy from overture.db.session import Database
lazy from overture.domain import (
    ArtType,
    CatalogMediaType,
    CollectionPosterStyle,
    MediaType,
    ServerAsset,
)
lazy from overture.schemas.art import SaveArtRequest, SaveCollectionArtRequest
lazy from overture.schemas.art_sets import ArtSetResponse, ArtSetSlot
lazy from overture.schemas.common import Status, StatusResponse
lazy from overture.schemas.library import ItemSelectionResponse, MediaItemRead
lazy from overture.services.art.collection_art import CollectionArtService
lazy from overture.services.art.service import ArtChoice, ArtService
lazy from overture.services.art_sets import ArtSets
lazy from overture.services.downloads.queue import QueuedJob
lazy from overture.services.tmdb_items import TmdbItemsService
lazy from overture.utils.errors import ConflictError, NotFoundError, UnavailableError
lazy from overture.utils.time import utc_now
lazy from tests.helpers.collection_helpers import managing_rule, stored_collection
lazy from tests.helpers.factories import seed_asset
lazy from tests.helpers.media_servers import served_item
lazy from tests.helpers.mediux import FakeMediux, image, image_url, set_row, set_title

WIDE = (3840, 2160)
MOVIE, SHOW, COLLECTION = CatalogMediaType


class Saving(ArtService):
    """Records what is saved; fails for the titles and slots a test names."""

    def __init__(self) -> None:
        self.saved: dict[int, list[ArtChoice]] = {}
        self.failing: set[int] = set()

    @override
    async def save_each(
        self, item_id: int, choices: Any
    ) -> tuple[list[QueuedJob | None], MediaItemRead]:
        if item_id in self.failing:
            raise UnavailableError("the host is busy")
        self.saved[item_id] = list(choices)
        return [], MediaItemRead.model_construct()


class SavingUnstored(TmdbItemsService):
    """Records what is saved for titles Overture does not store."""

    def __init__(self) -> None:
        self.saved: list[tuple[int, ArtType, str | None]] = []

    @override
    async def save_art(
        self,
        media_type: MediaType,
        tmdb_id: int,
        art_type: ArtType,
        season_num: int | None,
        body: SaveArtRequest,
    ) -> ItemSelectionResponse:
        self.saved.append((tmdb_id, art_type, body.url))
        return ItemSelectionResponse.model_construct()


class SavingCollections(CollectionArtService):
    def __init__(self) -> None:
        self.saved: list[tuple[int, ArtType, SaveCollectionArtRequest]] = []
        self.failing: set[ArtType] = set()

    @override
    async def save(
        self,
        collection_id: int,
        art_type: ArtType,
        body: SaveCollectionArtRequest,
        *,
        wait: bool = False,
    ) -> StatusResponse:
        if art_type in self.failing:
            raise UnavailableError("the server is down")
        self.saved.append((collection_id, art_type, body))
        return StatusResponse(status=Status.OK)


@dataclass(frozen=True, slots=True)
class Work:
    sets: ArtSets
    art: Saving
    collections: SavingCollections
    unstored: SavingUnstored


def _work(fake: FakeMediux, database: Database) -> Work:
    art, collections = Saving(), SavingCollections()
    unstored = SavingUnstored()
    return Work(
        ArtSets(
            database=database,
            mediux=fake.client,
            art=art,
            collection_art=collections,
            tmdb_items=unstored,
        ),
        art,
        collections,
        unstored,
    )


def _slots(shown: ArtSetResponse) -> list[ArtSetSlot]:
    return [piece.slot for piece in shown.pieces]


async def _store(session: AsyncSession, *rows: Any) -> None:
    for row in rows:
        session.add(row)
        await session.flush()
    await session.commit()


async def _dark(session: AsyncSession) -> None:
    show = served_item(id=1, title="Dark", media_type=MediaType.SHOW, tmdb_id=70523)
    seed_asset(show, ServerAsset.POSTER, url=image_url(1))
    await _store(
        session,
        show,
        *(
            Season(id=number + 10, media_item_id=1, season_num=number, file_count=8)
            for number in (1, 2, 3)
        ),
    )


def _dark_on_mediux() -> FakeMediux:
    seasons = [
        {"seasonNumber": 1, "poster": image(3)},
        {"seasonNumber": 2, "poster": None},
        {"seasonNumber": 8, "poster": None},
        {"seasonNumber": 9, "poster": image(9)},
    ]
    show = set_title(
        70523, poster=image(1), backdrop=image(2, size=WIDE), seasons=seasons
    )
    return FakeMediux(
        {
            "/shows/tmdb/70523": "/shows/70523",
            "/shows/70523/sets": [
                set_row(5, downloads=3, language="xx"),
                set_row(6, downloads=8),
            ],
            "/show-set/5": set_row(5, show=show),
            "/show-set/6": set_row(6, show=set_title(4, seasons=[])),
        }
    )


async def test_a_shows_set_fills_it_and_the_seasons_it_has(
    db_session: AsyncSession, database: Database
) -> None:
    await _dark(db_session)
    work = _work(_dark_on_mediux(), database)

    listed = (await work.sets.for_item(1)).sets
    assert [(row.set_id, row.kind, row.language) for row in listed] == [
        (6, SHOW, "en"),
        (5, SHOW, None),
    ]
    shown = await work.sets.of_item(1, SHOW, 5)
    assert [
        (piece.target, piece.slot.art_type, piece.slot.season_id, piece.selected)
        for piece in shown.pieces
    ] == [
        ("Dark", ArtType.POSTER, None, True),
        ("Dark", ArtType.BACKGROUND, None, False),
        ("Dark S01", ArtType.SEASON_POSTER, 11, False),
    ]
    assert {piece.art.creator for piece in shown.pieces} == {"maker"}
    # Season 9's poster has nowhere to go.
    assert shown.absent == 1

    result = await work.sets.apply_to_item(1, SHOW, 5, _slots(shown))
    assert (result.applied, result.errors) == (2, [])
    assert [
        (choice.art_type, choice.body.url, choice.season_id)
        for choice in work.art.saved[1]
    ] == [
        (ArtType.BACKGROUND, image_url(2), None),
        (ArtType.SEASON_POSTER, image_url(3), 11),
    ]


async def test_only_the_slots_named_are_filled(
    db_session: AsyncSession, database: Database
) -> None:
    await _dark(db_session)
    work = _work(_dark_on_mediux(), database)
    season = ArtSetSlot(
        art_type=ArtType.SEASON_POSTER,
        item_id=1,
        season_id=11,
        collection_id=None,
        tmdb_id=None,
    )
    # The Set has nothing for season 2.
    other = season.model_copy(update={"season_id": 12})
    result = await work.sets.apply_to_item(1, SHOW, 5, [season, other])
    assert (result.applied, result.errors) == (1, [])
    assert [choice.season_id for choice in work.art.saved[1]] == [11]


async def test_a_set_without_the_title_or_that_is_gone_is_not_found(
    db_session: AsyncSession, database: Database
) -> None:
    await _dark(db_session)
    await _store(
        db_session,
        stored_collection(
            id=1,
            server_item_id="c",
            media_type=MediaType.MOVIE,
            title="Saga",
        ),
    )
    fake = _dark_on_mediux()
    fake.data["/collection-set/8"] = set_row(8, collection=set_title(99, movies=[]))
    sets = _work(fake, database).sets
    with pytest.raises(NotFoundError, match="no art for the title"):
        await sets.of_item(1, SHOW, 6)
    with pytest.raises(NotFoundError, match="no longer has this Set"):
        await sets.of_item(1, SHOW, 7)
    with pytest.raises(NotFoundError, match="no art for the collection"):
        await sets.of_collection(1, 8)
    with pytest.raises(NotFoundError, match="no longer has this Set"):
        await sets.of_collection(1, 9)
    with pytest.raises(NotFoundError, match="Collection not found"):
        await sets.for_collection(2)
    with pytest.raises(NotFoundError, match="Item not found"):
        await sets.for_item(9)


async def test_sets_are_refused_while_mediux_is_off(
    db_session: AsyncSession, database: Database
) -> None:
    await _dark(db_session)
    await _store(db_session, AppSettings(mediux_art=False))
    fake = _dark_on_mediux()
    with pytest.raises(ConflictError, match="turned off in Settings"):
        await _work(fake, database).sets.for_item(1)
    assert fake.requests == []


async def _saga(session: AsyncSession) -> None:
    """Four of its five movies, one of which TMDB has placed in another collection."""
    collection: MediaCollection = stored_collection(
        id=1,
        server_item_id="c",
        media_type=MediaType.MOVIE,
        title="Saga",
        tmdb_collection_id=10,
    )
    movies: list[MediaItem] = [
        served_item(
            id=number,
            title=f"Part {number}",
            media_type=MediaType.MOVIE,
            tmdb_id=number,
            tmdb_collection_id=part_of,
        )
        for number, part_of in ((1, 10), (2, None), (3, 11), (4, 10))
    ]
    await _store(
        session,
        collection,
        managing_rule(1),
        *movies,
        *(
            MediaCollectionMember(
                collection_id=1, media_item_id=number, position=number
            )
            for number in (1, 2, 3, 4)
        ),
    )


def _saga_on_mediux() -> FakeMediux:
    movies = [
        set_title(1, poster=image(21), backdrop=image(22, size=(100, 100))),
        set_title(2, poster=image(23)),
        set_title(3, poster=image(24)),
        set_title(4, poster=image(25, extension="webp")),
        set_title(5, poster=image(26), backdrop=image(27, size=WIDE)),
    ]
    saga = set_title(10, poster=image(11), backdrop=image(12, size=WIDE), movies=movies)
    return FakeMediux(
        {
            "/collections/tmdb/10": "/collections/10",
            "/collections/10/sets": [set_row(7)],
            "/collection-set/7": set_row(7, collection=saga),
            "/movies/tmdb/1": "/movies/1",
            "/movies/imdb/tt6": "/movies/5",
        }
    )


#: What the Saga's Set holds, in order. Part 4's art is of a kind no one takes.
_SAGA_ART = [
    ("Saga", image_url(11)),
    ("Saga", image_url(12)),
    ("Part 1", image_url(21)),
    ("Part 2", image_url(23)),
    ("Part 3", image_url(24)),
    ("Title", image_url(26)),
    ("Title", image_url(27)),
]


def _shown(shown: ArtSetResponse) -> list[tuple[str, str]]:
    return [(piece.target, piece.art.url) for piece in shown.pieces]


async def test_a_collections_set_fills_it_and_its_movies(
    db_session: AsyncSession, database: Database
) -> None:
    await _saga(db_session)
    work = _work(_saga_on_mediux(), database)

    [listed] = (await work.sets.for_collection(1)).sets
    assert (listed.kind, listed.set_id) == (COLLECTION, 7)
    # A misshapen image, and one of a kind no server takes, are left out.
    shown = await work.sets.of_collection(1, 7)
    assert _shown(shown) == _SAGA_ART
    assert shown.absent == 0

    held = [piece.slot for piece in shown.pieces if piece.in_library]
    assert (await work.sets.apply_to_collection(1, 7, held)).applied == 5
    assert [
        (art_type, body.poster_style) for _, art_type, body in work.collections.saved
    ] == [
        (ArtType.POSTER, CollectionPosterStyle.INDIVIDUAL),
        (ArtType.BACKGROUND, None),
    ]
    assert set(work.art.saved) == {1, 2, 3}
    assert work.unstored.saved == []


async def test_a_movie_outside_the_library_is_stored_with_its_art(
    db_session: AsyncSession, database: Database
) -> None:
    await _saga(db_session)
    work = _work(_saga_on_mediux(), database)
    shown = await work.sets.of_collection(1, 7)
    outside = [piece.slot for piece in shown.pieces if not piece.in_library]
    assert {(slot.tmdb_id, slot.item_id) for slot in outside} == {(5, None)}

    assert (await work.sets.apply_to_collection(1, 7, outside)).applied == 2
    assert work.unstored.saved == [
        (5, ArtType.POSTER, image_url(26)),
        (5, ArtType.BACKGROUND, image_url(27)),
    ]
    assert work.art.saved == {}


async def test_a_movie_no_server_holds_any_more_is_outside_the_library(
    db_session: AsyncSession, database: Database
) -> None:
    await _saga(db_session)
    movie = await db_session.get_one(MediaItem, 2)
    movie.server_removed_at = utc_now()
    # The same movie as Part 3, which is still there.
    gone = served_item(id=9, title="Gone", media_type=MediaType.MOVIE, tmdb_id=3)
    gone.server_removed_at = utc_now()
    await _store(db_session, gone)
    work = _work(_saga_on_mediux(), database)
    shown = await work.sets.of_collection(1, 7)
    assert [
        (piece.slot.item_id, piece.in_library)
        for piece in shown.pieces
        if piece.slot.item_id is not None
    ] == [(1, True), (2, False), (3, True)]


async def test_a_slot_that_fails_leaves_the_rest_filled(
    db_session: AsyncSession, database: Database
) -> None:
    await _saga(db_session)
    work = _work(_saga_on_mediux(), database)
    work.art.failing = {1}
    work.collections.failing = {ArtType.BACKGROUND}
    slots = _slots(await work.sets.of_collection(1, 7))
    result = await work.sets.apply_to_collection(1, 7, slots)
    assert result.applied == 5
    assert result.errors == [
        "Saga background: the server is down",
        "Part 1: the host is busy",
    ]


async def test_a_movies_set_covers_its_franchise(
    db_session: AsyncSession, database: Database
) -> None:
    await _saga(db_session)
    # Known by its IMDb ID alone, which is what leads to it on Mediux.
    await _store(
        db_session,
        served_item(id=6, title="Part 5", media_type=MediaType.MOVIE, imdb_id="tt6"),
    )
    sets = _work(_saga_on_mediux(), database).sets
    assert _shown(await sets.of_item(1, COLLECTION, 7)) == _SAGA_ART
    opened = await sets.of_item(6, COLLECTION, 7)
    assert _shown(opened)[-1] == ("Part 5", image_url(27))
    assert all(piece.in_library for piece in opened.pieces)


async def test_a_collection_overture_does_not_manage_is_left_out(
    db_session: AsyncSession, database: Database
) -> None:
    await _saga(db_session)
    await db_session.delete(await db_session.get_one(CollectionRule, 1))
    await db_session.commit()
    shown = await _work(_saga_on_mediux(), database).sets.of_collection(1, 7)
    assert _shown(shown) == _SAGA_ART[2:]
    assert shown.absent == 2
