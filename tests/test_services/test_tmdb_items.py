"""TMDB results open unsaved and are stored by their first selection."""

lazy from collections.abc import Callable, Sequence
lazy from functools import partial
lazy from typing import Literal, override

lazy import pytest
lazy from pydantic import SecretStr
lazy from sqlmodel import col, select
lazy from sqlmodel.ext.asyncio.session import AsyncSession

lazy from overture.config import Settings
lazy from overture.db.ledger import read_asset, select_art
lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.models.season import Season
lazy from overture.db.models.settings import AppSettings
lazy from overture.db.session import Database
lazy from overture.domain import (
    ArtLanguageFilter,
    ArtSource,
    ArtType,
    AssetStatus,
    CatalogMediaType,
    CollectionPosterStyle,
    MediaType,
    ServerAsset,
    ThemeIdSource,
    TmdbSearchBy,
)
lazy from overture.integrations.mediux import MediuxClient
lazy from overture.integrations.tmdb import (
    TMDBClient,
    TmdbNamedKind,
)
lazy from overture.integrations.tmdb_wire import (
    CollectionAnswer,
    DetailsAnswer,
    FoundRecord,
    PersonRecord,
    TitleRecord,
)
lazy from overture.schemas.art import ArtCandidate, SaveArtRequest
lazy from overture.schemas.catalog import CatalogDraftUpdate
lazy from overture.schemas.themes import SelectThemeRequest, ThemeSearchResult
lazy from overture.schemas.tmdb import TmdbItemResult
lazy from overture.services import tmdb_items
lazy from overture.services.art import service as art_module
lazy from overture.services.art.candidates import ArtCandidates
lazy from overture.services.art.choice import ArtSelector
lazy from overture.services.art.matcher import ArtMatcher
lazy from overture.services.catalog.browse import CatalogBrowser
lazy from overture.services.downloads.queue import DownloadQueue, JobTarget
lazy from overture.services.removal import AssetRemover
lazy from overture.services.servers.images import RemoteImages
lazy from overture.services.storage.assets import AssetStorage
lazy from overture.services.storage.image_cache import ImageCache
lazy from overture.services.themes import ThemesService
lazy from overture.services.tmdb_items import TmdbItemsService
lazy from overture.utils.art_urls import PublicArtUrl
lazy from overture.utils.errors import (
    ConflictError,
    InvalidRequestError,
    NotFoundError,
    UnavailableError,
)
lazy from overture.utils.locks import KeyedLock
lazy from tests.helpers.asset_run_helpers import disable_catalog, enable_catalog
lazy from tests.helpers.factories import (
    catalog_entry,
    seed_asset,
    theme_of,
)
lazy from tests.helpers.media_servers import make_item
lazy from tests.helpers.mediux import FakeMediux, asset, image_url, no_mediux
lazy from tests.helpers.publishers import NullEventPublisher
lazy from tests.helpers.runtime_helpers import (
    NoopProviderRegistry,
    NoopTmdb,
    NoopYoutube,
    art_service,
    delete_before_announcing,
    idle_downloads,
    queued_targets,
    unused,
)
lazy from tests.helpers.waits import waits_for

IMAGE = "https://image.tmdb.org/t/p/original"
MATRIX = DetailsAnswer.model_validate(
    {
        "id": 603,
        "title": "The Matrix",
        "release_date": "1999-03-31",
        "imdb_id": "tt0133093",
        "poster_path": "/matrix.jpg",
    }
)
SHOW = DetailsAnswer.model_validate(
    {
        "id": 1399,
        "name": "Show",
        "first_air_date": "2011-04-17",
        "external_ids": {"tvdb_id": 121361},
        "seasons": [
            {"season_number": 0, "name": "Specials", "episode_count": 2},
            {"season_number": 1, "name": "Season 1", "episode_count": 10},
            {"season_number": 2, "name": "Announced", "episode_count": 0},
        ],
    }
)
COLLECTION = CollectionAnswer.model_validate(
    {
        "id": 2344,
        "name": "The Matrix Collection",
        "parts": [
            {"id": 604, "title": "The Matrix Reloaded", "release_date": "2003-05-15"},
            {"id": 603, "title": "The Matrix", "release_date": "1999-03-31"},
        ],
    }
)
POSTER = SaveArtRequest(url=f"{IMAGE}/chosen.jpg", width=1000, height=1500)


class FakeTmdb(NoopTmdb):
    def __init__(self, *, error: Exception | None = None) -> None:
        self.error = error
        self.calls: list[tuple[str, object]] = []

    def _check(self, call: str, arg: object) -> None:
        self.calls.append((call, arg))
        if self.error:
            raise self.error

    @override
    async def search(
        self, kind: Literal["movie", "tv", "collection"], query: str
    ) -> tuple[TitleRecord, ...]:
        self._check("search", kind)
        if kind == "collection":
            return (COLLECTION,)
        return (MATRIX,) if kind == "movie" else (SHOW,)

    @override
    async def get_details(
        self, media_type: MediaType, tmdb_id: int
    ) -> DetailsAnswer | None:
        self._check("details", tmdb_id)
        return {(MediaType.MOVIE, 603): MATRIX, (MediaType.SHOW, 1399): SHOW}.get(
            (media_type, tmdb_id)
        )

    @override
    async def get_collection(self, collection_id: int) -> CollectionAnswer | None:
        self._check("collection", collection_id)
        return COLLECTION if collection_id == COLLECTION.tmdb_id else None


class FakeYoutube(NoopYoutube):
    @override
    async def search(
        self,
        query: str = "",
        limit: int = 10,
        video_ids: Sequence[str] | None = None,
        *,
        wait: bool = True,
    ) -> list[ThemeSearchResult]:
        return [
            ThemeSearchResult(id=video_id, title="Main Theme", duration=95)
            for video_id in video_ids or []
        ]


@pytest.fixture
def tmdb_config(app_config: Settings) -> Settings:
    app_config.TMDB_READ_ACCESS_TOKEN = SecretStr("test-key")
    return app_config


def _asset_services(
    *,
    app_config: Settings,
    database: Database,
    tmdb: TMDBClient,
    downloads: DownloadQueue | None = None,
    mediux: MediuxClient | None = None,
) -> tuple[art_module.ArtService, ThemesService]:
    asset_storage = AssetStorage(app_config=app_config)
    downloads_svc = downloads or unused(DownloadQueue)
    remover = AssetRemover(
        asset_storage=asset_storage,
        provider_registry=NoopProviderRegistry(),
        database=database,
    )
    return (
        art_service(
            app_config=app_config,
            database=database,
            asset_storage=asset_storage,
            matcher=unused(ArtMatcher),
            downloads=downloads_svc,
            publisher=NullEventPublisher(),
            candidates=ArtCandidates(
                database=database,
                provider_registry=NoopProviderRegistry(),
                tmdb_client=tmdb,
                mediux=mediux or no_mediux(),
                app_config=app_config,
            ),
            images=unused(RemoteImages),
            image_cache=unused(ImageCache),
            remover=remover,
        ),
        ThemesService(
            database=database,
            asset_storage=asset_storage,
            downloads=downloads_svc,
            publisher=NullEventPublisher(),
            youtube_resolver=FakeYoutube(),
            remover=remover,
        ),
    )


def _service(
    *,
    app_config: Settings,
    database: Database,
    tmdb: TMDBClient | None = None,
    downloads: DownloadQueue | None = None,
    mediux: MediuxClient | None = None,
    asset_locks: KeyedLock[int | str] | None = None,
) -> TmdbItemsService:
    tmdb_client = tmdb or FakeTmdb()
    downloads = downloads or idle_downloads()
    art, themes = _asset_services(
        app_config=app_config,
        database=database,
        tmdb=tmdb_client,
        downloads=downloads,
        mediux=mediux,
    )
    return TmdbItemsService(
        app_config=app_config,
        database=database,
        tmdb_client=tmdb_client,
        art=art,
        art_selector=ArtSelector(
            app_config=app_config,
            database=database,
            images=unused(RemoteImages),
            image_cache=unused(ImageCache),
        ),
        themes=themes,
        downloads=downloads,
        asset_locks=asset_locks or KeyedLock[int | str](),
        publisher=NullEventPublisher(),
        catalog=CatalogBrowser(database=database),
    )


async def _items(db_session: AsyncSession) -> list[MediaItem]:
    db_session.expire_all()
    return list((await db_session.exec(select(MediaItem))).all())


@pytest.fixture
def make_service(
    tmdb_config: Settings, database: Database
) -> Callable[..., TmdbItemsService]:
    return partial(_service, app_config=tmdb_config, database=database)


async def test_a_title_search_lists_movies_then_collections(
    make_service: Callable[..., TmdbItemsService], db_session: AsyncSession
) -> None:
    db_session.add(make_item(id=7, tmdb_id=603))
    await db_session.commit()

    response = await make_service().search(MediaType.MOVIE, " matrix ")

    assert [
        (result.kind, result.tmdb_id, getattr(result, "existing_item_id", None))
        for result in response.results
    ] == [("item", 603, 7), ("collection", 2344, None)]


async def test_a_number_is_looked_up_as_an_id_and_searched_as_a_title(
    make_service: Callable[..., TmdbItemsService],
) -> None:
    tmdb = FakeTmdb()
    service = make_service(tmdb=tmdb)

    movies = await service.search(MediaType.MOVIE, "603")
    movie_calls = sorted(tmdb.calls, key=str)
    tmdb.calls.clear()
    # "1917" names no show, so only the title search finds anything.
    shows = await service.search(MediaType.SHOW, "1917")

    # The ID and the title search both find The Matrix; it is listed once.
    assert [(result.kind, result.tmdb_id) for result in movies.results] == [
        ("item", 603),
        ("collection", 2344),
    ]
    assert movie_calls == [
        ("collection", 603),
        ("details", 603),
        ("search", "collection"),
        ("search", "movie"),
    ]
    assert [result.tmdb_id for result in shows.results] == [1399]
    assert sorted(tmdb.calls, key=str) == [("details", 1917), ("search", "tv")]


async def test_a_collection_lists_its_movies_oldest_first(
    make_service: Callable[..., TmdbItemsService],
) -> None:
    response = await make_service().collection(2344)

    assert [item.tmdb_id for item in response.items] == [603, 604]


@pytest.mark.parametrize("draft_poster", [f"{IMAGE}/draft.jpg", None])
async def test_catalog_members_use_only_catalog_or_draft_artwork(
    make_service: Callable[..., TmdbItemsService],
    draft_poster: str | None,
    db_session: AsyncSession,
    *,
    database: Database,
) -> None:
    class Tmdb(FakeTmdb):
        @override
        async def get_collection(self, collection_id: int) -> CollectionAnswer:
            return CollectionAnswer.model_validate(
                {
                    "id": collection_id,
                    "parts": [
                        {
                            "id": tmdb_id,
                            "title": title,
                            "release_date": f"{year}-01-01",
                            "poster_path": f"/tmdb-{tmdb_id}.jpg",
                        }
                        for tmdb_id, title, year in (
                            (603, "The Matrix", 1999),
                            (604, "The Matrix Reloaded", 2003),
                            (605, "Missing", 2005),
                        )
                    ],
                }
            )

    library = MediaItem(media_type=MediaType.MOVIE, tmdb_id=605, title="Library movie")
    select_art(library, ServerAsset.POSTER, PublicArtUrl(f"{IMAGE}/library.jpg"))
    seed_asset(library, ArtType.POSTER, file_hash="local")
    db_session.add_all(
        [
            library,
            catalog_entry(
                tmdb_id=603,
                title="Catalog Matrix",
                year=1999,
                poster_url=f"{IMAGE}/catalog.jpg",
            ),
            catalog_entry(
                tmdb_id=604,
                title="Unillustrated movie",
                year=2003,
            ),
        ]
    )
    await db_session.commit()
    await enable_catalog(db_session)
    browser = CatalogBrowser(database=database)
    service = make_service(tmdb=Tmdb())

    async def members() -> dict[int, TmdbItemResult]:
        response = await service.collection(2344, artwork_source=ArtSource.OVERTUREDB)
        return {member.tmdb_id: member for member in response.items}

    original = await members()
    assert original[603].poster_url == f"{IMAGE}/catalog.jpg"
    assert (
        original[603].poster_preview_url
        == "https://image.tmdb.org/t/p/w342/catalog.jpg"
    )
    assert original[603].title == "Catalog Matrix"
    assert original[604].catalog_entry_key == "tmdb-604"
    assert original[604].poster_url is None
    assert original[605].catalog_entry_key is None
    assert original[605].poster_url is None
    assert original[605].existing_item_id == library.id

    await browser.save_draft(
        CatalogMediaType.MOVIE,
        "tmdb-603",
        CatalogDraftUpdate(poster_url=draft_poster, tmdb_id=606),
    )
    drafted = await members()
    assert drafted[603].poster_url == draft_poster
    assert drafted[603].catalog_entry_key == "tmdb-603"
    if draft_poster is None:
        assert drafted[603].poster_preview_url is None
    await browser.discard_draft(CatalogMediaType.MOVIE, "tmdb-603")
    assert (await members())[603].poster_url == f"{IMAGE}/catalog.jpg"

    tmdb = await service.collection(2344)
    assert all(
        member.poster_url == f"{IMAGE}/tmdb-{member.tmdb_id}.jpg"
        for member in tmdb.items
    )


async def test_catalog_member_artwork_requires_an_enabled_catalog(
    make_service: Callable[..., TmdbItemsService], db_session: AsyncSession
) -> None:
    await disable_catalog(db_session)
    with pytest.raises(ConflictError, match="disabled"):
        await make_service().collection(2344, artwork_source=ArtSource.OVERTUREDB)


async def test_the_preview_names_a_stored_item_matched_by_any_id(
    make_service: Callable[..., TmdbItemsService], db_session: AsyncSession
) -> None:
    db_session.add(make_item(id=9, media_type=MediaType.SHOW, tvdb_id=121361))
    await db_session.commit()
    service = make_service()

    show = await service.preview(MediaType.SHOW, 1399)
    movie = await service.preview(MediaType.MOVIE, 603)

    assert show.existing_item_id == 9
    assert [season.season_num for season in show.seasons] == [0, 1]
    assert movie.existing_item_id is None
    # The preview the sidebar's search result shows, so the poster appears at once.
    assert movie.poster_preview_url == "https://image.tmdb.org/t/p/w342/matrix.jpg"


async def test_the_first_artwork_stores_the_item_and_records_only_the_choice(
    make_service: Callable[..., TmdbItemsService], db_session: AsyncSession
) -> None:
    service = make_service()

    first = await service.save_art(MediaType.MOVIE, 603, ArtType.POSTER, None, POSTER)
    again = await service.save_art(
        MediaType.MOVIE,
        603,
        ArtType.BACKGROUND,
        None,
        SaveArtRequest(url=f"{IMAGE}/bg.jpg", width=1920, height=1080),
    )

    assert first.selection.status == "selected"
    assert first.selection.job_id is None
    assert again.item.id == first.item.id
    assert again.item.art_status == "complete"
    (item,) = await _items(db_session)
    assert (item.title, item.year, item.tmdb_id, item.imdb_id, item.folder_path) == (
        "The Matrix",
        1999,
        603,
        "tt0133093",
        None,
    )
    assert read_asset(item, ServerAsset.POSTER).url == f"{IMAGE}/chosen.jpg"


async def test_a_refused_choice_stores_nothing(
    make_service: Callable[..., TmdbItemsService], db_session: AsyncSession
) -> None:
    service = make_service()

    with pytest.raises(InvalidRequestError):
        await service.save_art(
            MediaType.MOVIE,
            603,
            ArtType.POSTER,
            None,
            SaveArtRequest(url=f"{IMAGE}/wide.jpg", width=1920, height=1080),
        )

    assert await _items(db_session) == []


async def test_a_season_poster_stores_the_show_with_its_seasons(
    make_service: Callable[..., TmdbItemsService], db_session: AsyncSession
) -> None:
    service = make_service()

    with pytest.raises(InvalidRequestError):
        await service.save_art(MediaType.SHOW, 1399, ArtType.SEASON_POSTER, 2, POSTER)
    response = await service.save_art(
        MediaType.SHOW, 1399, ArtType.SEASON_POSTER, 1, POSTER
    )

    seasons = (
        await db_session.exec(select(Season).order_by(col(Season.season_num)))
    ).all()
    assert [(season.season_num, season.episode_count) for season in seasons] == [
        (0, 0),
        (1, 0),
    ]
    assert read_asset(seasons[1], ServerAsset.SEASON_POSTER).url == POSTER.url
    assert response.item.tvdb_id == 121361


async def test_the_first_theme_stores_the_item_with_the_video_details(
    make_service: Callable[..., TmdbItemsService], db_session: AsyncSession
) -> None:
    response = await make_service().select_theme(
        MediaType.MOVIE, 603, SelectThemeRequest(youtube_id="abcDEF123_4")
    )

    assert response.selection.status == "selected"
    assert response.item.assets.theme.status == "complete"
    (item,) = await _items(db_session)
    assert (
        theme_of(item).youtube_id,
        theme_of(item).youtube_id_source,
        theme_of(item).youtube_title,
        theme_of(item).youtube_duration,
    ) == ("abcDEF123_4", ThemeIdSource.SELECTION, "Main Theme", 95)


async def test_unsaved_items_see_what_overturedb_holds(
    make_service: Callable[..., TmdbItemsService], db_session: AsyncSession
) -> None:
    await enable_catalog(db_session)
    db_session.add(
        catalog_entry(
            tmdb_id=603,
            poster_url=f"{IMAGE}/curated.jpg",
            youtube_id_overturedb="abcDEF123_4",
        )
    )
    await db_session.commit()
    service = make_service()

    sources = await service.art_sources(MediaType.MOVIE, 603, ArtType.POSTER, None)
    preview = await service.preview(MediaType.MOVIE, 603)

    assert [c.url for c in sources.sources[ArtSource.OVERTUREDB]] == [
        f"{IMAGE}/curated.jpg"
    ]
    assert preview.youtube_id_overturedb == "abcDEF123_4"
    assert await _items(db_session) == []


async def test_tmdb_must_be_configured_and_reachable(
    app_config: Settings, database: Database
) -> None:
    with pytest.raises(ConflictError):
        await _service(app_config=app_config, database=database).search(
            MediaType.MOVIE, "matrix"
        )
    app_config.TMDB_READ_ACCESS_TOKEN = SecretStr("test-key")
    failing = FakeTmdb(error=UnavailableError("down"))
    with pytest.raises(UnavailableError):
        await _service(app_config=app_config, database=database, tmdb=failing).preview(
            MediaType.MOVIE, 603
        )
    with pytest.raises(NotFoundError):
        await _service(app_config=app_config, database=database).preview(
            MediaType.MOVIE, 1
        )


async def test_a_stored_item_without_a_folder_records_choices_only(
    db_session: AsyncSession,
    *,
    tmdb_config: Settings,
    database: Database,
) -> None:
    db_session.add(
        make_item(id=5, folder_path=None, server_item_id=None, library_id=None)
    )
    await db_session.commit()
    downloads = idle_downloads()
    art_service, themes = _asset_services(
        app_config=tmdb_config, database=database, tmdb=FakeTmdb(), downloads=downloads
    )

    art = await art_service.save(5, ArtType.POSTER, POSTER)
    theme = await themes.select(5, "abcDEF123_4")
    with pytest.raises(InvalidRequestError):
        await art_service.save(
            5,
            ArtType.BACKGROUND,
            SaveArtRequest(
                url="http://127.0.0.1:32400/library/metadata/1/art.jpg",
                width=1920,
                height=1080,
            ),
        )

    assert (art.selection.status, art.selection.job_id, theme.selection.status) == (
        "selected",
        None,
        "selected",
    )
    assert queued_targets(downloads) == []
    (item,) = await _items(db_session)
    assert read_asset(item, ServerAsset.POSTER).url == POSTER.url
    assert theme_of(item).youtube_id_source == ThemeIdSource.SELECTION


async def test_tmdb_item_with_folder_queues_what_is_chosen(
    make_service: Callable[..., TmdbItemsService], db_session: AsyncSession
) -> None:
    db_session.add(
        make_item(
            id=7,
            tmdb_id=603,
            media_type=MediaType.MOVIE,
            title="The Matrix",
            folder_path="/media/movies/The Matrix (1999)",
        )
    )
    await db_session.commit()
    downloads = idle_downloads()
    service = make_service(tmdb=FakeTmdb(), downloads=downloads)

    art = await service.save_art(MediaType.MOVIE, 603, ArtType.POSTER, None, POSTER)
    assert art.selection.status == "enqueued"
    assert art.selection.job_id == downloads.active[0].id
    assert queued_targets(downloads) == [
        JobTarget(ServerAsset.POSTER, str(POSTER.url), media_item_id=7)
    ]

    theme = await service.select_theme(
        MediaType.MOVIE, 603, SelectThemeRequest(youtube_id="abcDEF123_4")
    )
    assert theme.selection.status == "enqueued"
    assert theme.selection.job_id == downloads.active[1].id
    assert queued_targets(downloads)[1] == JobTarget(
        ServerAsset.THEME, "abcDEF123_4", media_item_id=7
    )


async def test_a_choice_for_a_stored_title_waits_for_work_on_it(
    make_service: Callable[..., TmdbItemsService], db_session: AsyncSession
) -> None:
    db_session.add(make_item(id=7, tmdb_id=603, media_type=MediaType.MOVIE))
    await db_session.commit()
    locks = KeyedLock[int | str]()
    service = make_service(asset_locks=locks)

    saved = await waits_for(
        locks, 7, service.save_art(MediaType.MOVIE, 603, ArtType.POSTER, None, POSTER)
    )

    assert saved.item.id == 7


async def test_catalog_collection_art_uses_saved_candidate_policy(
    make_service: Callable[..., TmdbItemsService],
    database: Database,
) -> None:
    class CollectionArtTmdb(FakeTmdb):
        @override
        async def art_candidates(
            self,
            media_type: MediaType | CatalogMediaType,
            tmdb_id: int,
            art_type: ArtType,
            *,
            season_num: int | None = None,
            language_filter: ArtLanguageFilter = ArtLanguageFilter.EN_NULL,
        ) -> list[ArtCandidate]:
            assert media_type == CatalogMediaType.COLLECTION
            assert tmdb_id == 10
            assert language_filter == ArtLanguageFilter.EN_NULL
            return [
                ArtCandidate(
                    url=f"{IMAGE}/poster.jpg",
                    width=1000,
                    height=1500,
                    art_type=art_type,
                    source="tmdb",
                ),
                ArtCandidate(
                    url=f"{IMAGE}/wrong-shape.jpg",
                    width=1000,
                    height=1000,
                    art_type=art_type,
                    source="tmdb",
                ),
            ]

    service = make_service(tmdb=CollectionArtTmdb())
    result = await service.art_sources(
        CatalogMediaType.COLLECTION, 10, ArtType.POSTER, None
    )
    assert [art.url for art in result.sources["tmdb"]] == [f"{IMAGE}/poster.jpg"]
    with pytest.raises(InvalidRequestError, match="Collections have no season posters"):
        await service.art_sources(
            CatalogMediaType.COLLECTION, 10, ArtType.SEASON_POSTER, 1
        )
    async with database.read_session() as session:
        assert await _items(session) == []


async def test_a_catalog_collection_offers_mediux_art_without_tmdb(
    app_config: Settings, database: Database
) -> None:
    mediux = FakeMediux(
        {
            "/collections/tmdb/10": "/collections/10",
            "/collections/10/assets": {
                "posters": [asset(1)],
                "backdrops": [asset(2, size=(1920, 1080))],
            },
        }
    )
    service = _service(app_config=app_config, database=database, mediux=mediux.client)

    async def offered(
        art_type: ArtType,
    ) -> dict[str, list[tuple[str, CollectionPosterStyle | None]]]:
        found = await service.art_sources(
            CatalogMediaType.COLLECTION, 10, art_type, None
        )
        return {
            source: [(art.url, art.poster_style) for art in listed]
            for source, listed in found.sources.items()
        }

    # A creator's poster is made for its collection alone.
    assert await offered(ArtType.POSTER) == {
        "mediux": [(image_url(1), CollectionPosterStyle.INDIVIDUAL)]
    }
    assert await offered(ArtType.BACKGROUND) == {"mediux": [(image_url(2), None)]}
    async with database.write_session() as session:
        await session.merge(AppSettings(mediux_art=False))
    assert await offered(ArtType.POSTER) == {}


class FakeTmdbFinder(FakeTmdb):
    def __init__(self, *, found: bool = True) -> None:
        super().__init__()
        self._found = found

    @override
    async def get_person(self, person_id: int) -> PersonRecord | None:
        return PersonRecord.model_validate(
            {
                "id": person_id,
                "name": "Tom Hanks",
                "known_for_department": "Acting",
            }
        )

    @override
    async def search_named(
        self, kind: TmdbNamedKind, query: str
    ) -> tuple[FoundRecord, ...]:
        return ()

    @override
    async def get_list_name(self, list_id: int) -> str | None:
        return "Best of the year"

    @override
    async def list_titles(
        self, list_id: int, media_type: MediaType
    ) -> tuple[TitleRecord, ...]:
        return (MATRIX,)

    @override
    async def search_people(self, query: str) -> tuple[PersonRecord, ...]:
        self._check("search_people", query)
        if not self._found:
            return ()
        return (
            PersonRecord.model_validate(
                {
                    "id": 6384,
                    "name": "Keanu Reeves",
                    "known_for_department": "Acting",
                }
            ),
        )

    @override
    async def person_titles(
        self, person_id: int, media_type: MediaType
    ) -> tuple[TitleRecord, ...]:
        self._check("person_titles", person_id)
        return (MATRIX,)

    @override
    async def get_named(self, kind: TmdbNamedKind, tmdb_id: int) -> FoundRecord | None:
        self._check(f"get_{kind}", tmdb_id)
        return FoundRecord.model_validate({"id": tmdb_id, "name": "Village Roadshow"})

    @override
    async def discover(
        self, media_type: MediaType, by: TmdbNamedKind, tmdb_id: int
    ) -> tuple[TitleRecord, ...]:
        self._check(f"discover_{by}", tmdb_id)
        return (MATRIX,)


async def test_a_search_lists_the_titles_of_a_person_company_or_list(
    make_service: Callable[..., TmdbItemsService],
) -> None:
    tmdb = FakeTmdbFinder()
    service = make_service(tmdb=tmdb)

    by_person = await service.search(MediaType.MOVIE, "keanu", TmdbSearchBy.PERSON)
    by_company = await service.search(
        MediaType.MOVIE,
        "https://www.themoviedb.org/company/79-village-roadshow-pictures",
        TmdbSearchBy.COMPANY,
    )
    by_list = await service.search(MediaType.MOVIE, "not a list", TmdbSearchBy.LIST)

    assert by_person.matched == "Keanu Reeves"
    assert [result.title for result in by_person.results] == ["The Matrix"]
    assert by_company.matched == "Village Roadshow"
    assert ("get_company", 79) in tmdb.calls
    assert ("discover_company", 79) in tmdb.calls
    # A list is found by its ID or link only: TMDB cannot search lists.
    assert (by_list.matched, by_list.results) == (None, [])
    listed = await service.search(MediaType.MOVIE, "28", TmdbSearchBy.LIST)
    assert listed.matched == "Best of the year"
    assert [result.title for result in listed.results] == ["The Matrix"]


async def test_a_search_that_names_nobody_lists_nothing(
    make_service: Callable[..., TmdbItemsService],
) -> None:
    service = make_service(tmdb=FakeTmdbFinder(found=False))

    for by in (TmdbSearchBy.PERSON, TmdbSearchBy.KEYWORD):
        response = await service.search(MediaType.MOVIE, "nobody", by)
        assert (response.matched, response.results) == (None, [])
    assert (await service.search(MediaType.MOVIE, " ")).results == []
    assert (await service.search_people(" ")).results == []


async def test_a_number_finds_the_person_with_that_id_first(
    make_service: Callable[..., TmdbItemsService],
) -> None:
    service = make_service(tmdb=FakeTmdbFinder())

    people = await service.search_people("31")

    assert [(entry.tmdb_id, entry.name) for entry in people.results] == [
        (31, "Tom Hanks"),
        (6384, "Keanu Reeves"),
    ]


async def test_a_digit_that_is_no_number_is_searched_only_as_text(
    make_service: Callable[..., TmdbItemsService],
) -> None:
    tmdb = FakeTmdbFinder()
    service = make_service(tmdb=tmdb)

    titles = await service.search(MediaType.SHOW, "²")
    people = await service.search_people("²")

    assert [result.tmdb_id for result in titles.results] == [1399]
    assert [person.tmdb_id for person in people.results] == [6384]
    assert tmdb.calls == [("search", "tv"), ("search_people", "²")]


async def test_saving_art_for_a_new_tmdb_item_applies_catalog_theme_need(
    make_service: Callable[..., TmdbItemsService], db_session: AsyncSession
) -> None:
    await enable_catalog(db_session)
    db_session.add(
        catalog_entry(tmdb_id=603, media_type=MediaType.MOVIE, no_theme=True)
    )
    await db_session.commit()
    service = make_service(tmdb=FakeTmdb())

    response = await service.save_art(
        MediaType.MOVIE, 603, ArtType.POSTER, None, POSTER
    )

    assert response.item.assets.theme.needed is False
    assert response.item.assets.theme.status is AssetStatus.COMPLETE
    (item,) = await _items(db_session)
    assert read_asset(item, ServerAsset.THEME).needed is False


async def test_a_collection_tmdb_lacks_is_not_found(
    make_service: Callable[..., TmdbItemsService],
) -> None:
    service = make_service()

    with pytest.raises(NotFoundError, match="no collection 1"):
        await service.collection(1)


async def test_a_season_the_stored_show_lacks_takes_no_poster(
    make_service: Callable[..., TmdbItemsService], db_session: AsyncSession
) -> None:
    db_session.add(make_item(id=7, media_type=MediaType.SHOW, tmdb_id=1399))
    await db_session.commit()
    service = make_service()

    with pytest.raises(InvalidRequestError, match="has no season 1"):
        await service.save_art(MediaType.SHOW, 1399, ArtType.SEASON_POSTER, 1, POSTER)


async def test_an_item_deleted_once_its_choice_is_stored_is_not_found(
    make_service: Callable[..., TmdbItemsService],
    monkeypatch: pytest.MonkeyPatch,
    database: Database,
) -> None:
    delete_before_announcing(monkeypatch, tmdb_items, database)
    service = make_service()

    with pytest.raises(NotFoundError, match="Item not found"):
        await service.save_art(MediaType.MOVIE, 603, ArtType.POSTER, None, POSTER)
