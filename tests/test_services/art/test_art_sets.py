"""A Mediux Set fills every slot it has art for, as if each had been chosen."""

lazy from dataclasses import dataclass
lazy from typing import Any, override

lazy import pytest
lazy from sqlmodel.ext.asyncio.session import AsyncSession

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
lazy from overture.schemas.art import SaveCollectionArtRequest
lazy from overture.schemas.common import Status, StatusResponse
lazy from overture.schemas.library import MediaItemRead
lazy from overture.services.art.collection_art import CollectionArtService
lazy from overture.services.art.service import ArtChoice, ArtService
lazy from overture.services.art.sets import ArtSets
lazy from overture.services.downloads.queue import QueuedJob
lazy from overture.utils.errors import ConflictError, NotFoundError, UnavailableError
lazy from overture.utils.time import utc_now
lazy from tests.helpers.collection_helpers import stored_collection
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
        self.collections = self.saved_collections = SavingCollections()

    @override
    async def save_each(
        self, item_id: int, choices: Any
    ) -> tuple[list[QueuedJob | None], MediaItemRead]:
        if item_id in self.failing:
            raise UnavailableError("the host is busy")
        self.saved[item_id] = list(choices)
        return [], MediaItemRead.model_construct()


class SavingCollections(CollectionArtService):
    def __init__(self) -> None:
        self.saved: list[tuple[int, ArtType, SaveCollectionArtRequest]] = []
        self.failing: set[ArtType] = set()

    @override
    async def save(
        self, collection_id: int, art_type: ArtType, body: SaveCollectionArtRequest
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


def _work(fake: FakeMediux, database: Database) -> Work:
    art = Saving()
    return Work(
        ArtSets(database=database, mediux=fake.client, art=art),
        art,
        art.saved_collections,
    )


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
        (piece.target, piece.art_type, piece.season_id, piece.selected)
        for piece in shown.pieces
    ] == [
        ("Dark", ArtType.POSTER, None, True),
        ("Dark", ArtType.BACKGROUND, None, False),
        ("Dark S01", ArtType.SEASON_POSTER, 11, False),
    ]
    assert {piece.art.creator for piece in shown.pieces} == {"maker"}

    result = await work.sets.apply_to_item(1, SHOW, 5)
    assert (result.applied, result.errors) == (2, [])
    assert [
        (choice.art_type, choice.body.url, choice.season_id)
        for choice in work.art.saved[1]
    ] == [
        (ArtType.BACKGROUND, image_url(2), None),
        (ArtType.SEASON_POSTER, image_url(3), 11),
    ]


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
            last_synced_at=utc_now(),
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
    """Four movies: one of another TMDB collection, and one Mediux does not have."""
    collection: MediaCollection = stored_collection(
        id=1,
        server_item_id="c",
        media_type=MediaType.MOVIE,
        title="Saga",
        tmdb_collection_id=10,
        last_synced_at=utc_now(),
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
        set_title(501, poster=image(21), backdrop=image(22, size=(100, 100))),
        set_title(502, poster=image(23)),
        set_title(503, poster=image(24)),
        set_title(504, poster=image(25, extension="webp")),
    ]
    saga = set_title(10, poster=image(11), backdrop=image(12, size=WIDE), movies=movies)
    return FakeMediux(
        {
            "/collections/tmdb/10": "/collections/10",
            "/collections/10/sets": [set_row(7)],
            "/collection-set/7": set_row(7, collection=saga),
            "/movies/tmdb/1": "/movies/501",
            "/movies/tmdb/2": "/movies/502",
            "/movies/tmdb/3": "/movies/503",
        }
    )


async def test_a_collections_set_fills_it_and_its_movies(
    db_session: AsyncSession, database: Database
) -> None:
    await _saga(db_session)
    work = _work(_saga_on_mediux(), database)

    [listed] = (await work.sets.for_collection(1)).sets
    assert (listed.kind, listed.set_id) == (COLLECTION, 7)
    # A misshapen image, and a movie of another collection, are left out.
    shown = await work.sets.of_collection(1, 7)
    assert [(piece.target, piece.art.url) for piece in shown.pieces] == [
        ("Saga", image_url(11)),
        ("Saga", image_url(12)),
        ("Part 1", image_url(21)),
        ("Part 2", image_url(23)),
    ]

    assert (await work.sets.apply_to_collection(1, 7)).applied == 4
    assert [
        (art_type, body.poster_style) for _, art_type, body in work.collections.saved
    ] == [
        (ArtType.POSTER, CollectionPosterStyle.INDIVIDUAL),
        (ArtType.BACKGROUND, None),
    ]
    assert set(work.art.saved) == {1, 2}


async def test_a_slot_that_fails_leaves_the_rest_filled(
    db_session: AsyncSession, database: Database
) -> None:
    await _saga(db_session)
    work = _work(_saga_on_mediux(), database)
    work.art.failing = {1}
    work.collections.failing = {ArtType.BACKGROUND}
    result = await work.sets.apply_to_collection(1, 7)
    assert result.applied == 2
    assert result.errors == [
        "Saga background: the server is down",
        "Part 1: the host is busy",
    ]


async def test_a_movie_takes_its_art_from_its_collections_set(
    db_session: AsyncSession, database: Database
) -> None:
    await _saga(db_session)
    work = _work(_saga_on_mediux(), database)
    shown = await work.sets.of_item(2, COLLECTION, 7)
    assert [(piece.target, piece.art.url) for piece in shown.pieces] == [
        ("Part 2", image_url(23))
    ]
