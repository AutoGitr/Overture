"""Library service reads, writes and local images against an isolated database."""

lazy import asyncio
lazy from datetime import UTC, datetime
lazy from pathlib import Path
lazy from typing import Any, cast
lazy from unittest.mock import patch

lazy import pytest
lazy from PIL import Image
lazy from sqlmodel import text
lazy from sqlmodel.ext.asyncio.session import AsyncSession

lazy from overture.config import Settings
lazy from overture.db.ledger import select_art
lazy from overture.db.models.media_collection import (
    MediaCollection,
    MediaCollectionMember,
)
lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.models.media_item_copy import SeasonCopy
lazy from overture.db.models.season import Season
lazy from overture.db.models.settings import AppSettings
lazy from overture.db.session import Database
lazy from overture.domain import (
    ArtSource,
    ArtType,
    AspectRatioTolerance,
    ImageSize,
    MediaType,
    MetadataIssue,
    ServerAsset,
    ServerType,
)
lazy from overture.media_servers.adapters import ServerSection
lazy from overture.repositories.libraries import LibraryRepository
lazy from overture.schemas.common import Status, StatusResponse
lazy from overture.schemas.library import ItemIds, MediaItemListResponse
lazy from overture.services import library as library_module
lazy from overture.services.downloads.queue import DownloadQueue, JobTarget
lazy from overture.services.downloads.youtube import YouTubeResolver
lazy from overture.services.image_workers import ImageWorkers
lazy from overture.services.library import LibraryService
lazy from overture.services.records import database_record
lazy from overture.services.served import Keep, ServedFile
lazy from overture.services.servers.images import RemoteImages
lazy from overture.services.storage.assets import AssetStorage
lazy from overture.services.storage.image_cache import ImageCache
lazy from overture.services.storage.media_files import PathTraversalError
lazy from overture.utils.art_urls import PublicArtUrl
lazy from overture.utils.assets import season_poster_candidates
lazy from overture.utils.errors import InvalidRequestError, NotFoundError
lazy from overture.utils.hashing import compute_file_hash
lazy from overture.utils.time import utc_now
lazy from overture.utils.types import JsonValue
lazy from tests.helpers.factories import (
    catalog_entry,
    png_header,
    seed_asset,
    seed_theme,
)
lazy from tests.helpers.media_servers import TEST_SERVER, TEST_SERVER_ID, served_item
lazy from tests.helpers.publishers import NullEventPublisher
lazy from tests.helpers.runtime_helpers import (
    NoopProviderRegistry,
    RecordingPublisher,
    make_downloads,
    make_runtime,
    static_images,
    unused,
)


async def _listed(
    service: LibraryService, media_type: MediaType | None = None
) -> MediaItemListResponse:
    """The library list as the client receives it."""
    response = await service.list_items(media_type=media_type)
    return MediaItemListResponse.model_validate_json(response.content)


@pytest.fixture
def library_service(
    tmp_path: Path, *, app_config: Settings, database: Database
) -> LibraryService:
    return make_runtime(
        config_dir=tmp_path, database=database, app_config=app_config
    ).library


_HELD = "https://image.tmdb.org/t/p/original/held.jpg"


@pytest.mark.parametrize(
    ("poster", "theme", "selections"),
    [
        # TMDB's sized rendition is the same artwork as its original.
        (
            "https://image.tmdb.org/t/p/w500/held.jpg",
            "heldTheme01",
            ("matching", "matching"),
        ),
        (
            "https://image.tmdb.org/t/p/original/other.jpg",
            "heldTheme01",
            ("different", "matching"),
        ),
        (_HELD, "otherTheme1", ("matching", "different")),
        # A selection only OvertureDB has is a difference.
        (None, None, ("different", "different")),
    ],
)
async def test_library_reports_how_each_selection_agrees_with_the_catalog(
    library_service: LibraryService,
    db_session: AsyncSession,
    poster: str | None,
    theme: str | None,
    selections: tuple[str, str],
) -> None:
    item = seed_theme(
        MediaItem(id=1, media_type=MediaType.MOVIE, title="Heat", tmdb_id=949), theme
    )
    seed_asset(item, ArtType.POSTER, url=poster)
    db_session.add_all(
        [
            item,
            catalog_entry(
                tmdb_id=949,
                poster_url=_HELD,
                youtube_id_themerrdb="heldTheme01",
            ),
        ]
    )
    await db_session.commit()

    result = await _listed(library_service)
    held = result.items[0].catalog_selections
    assert held is not None
    poster_agrees, theme_agrees = selections
    # The movie has no background, nor does OvertureDB, and no seasons.
    assert (held.poster, held.background, held.season_posters, held.theme) == (
        poster_agrees,
        "matching",
        None,
        theme_agrees,
    )


@pytest.mark.parametrize(
    ("tmdb_id", "tvdb_id", "imdb_id", "agreement"),
    [
        (10, 20, "tt0000030", "matching"),
        (11, 20, "tt0000030", "mismatching"),
        (10, 21, "tt0000030", "mismatching"),
        (10, 20, "tt0000031", "mismatching"),
        (10, 20, "", "matching"),
        (10, None, None, "matching"),
        (None, 20, None, "matching"),
        (None, None, "tt0000030", "matching"),
        (11, 21, "tt0000031", None),
        (None, None, None, None),
    ],
)
async def test_library_reports_whether_catalog_ids_agree(
    library_service: LibraryService,
    db_session: AsyncSession,
    tmdb_id: int | None,
    tvdb_id: int | None,
    imdb_id: str | None,
    agreement: str | None,
) -> None:
    db_session.add(
        MediaItem(
            id=1,
            media_type=MediaType.SHOW,
            title="Show",
            tmdb_id=tmdb_id,
            tvdb_id=tvdb_id,
            imdb_id=imdb_id,
        )
    )
    db_session.add(
        catalog_entry(
            media_type=MediaType.SHOW,
            tmdb_id=10,
            tvdb_id=20,
            imdb_id="tt0000030",
        )
    )
    await db_session.commit()

    result = await _listed(library_service)
    detail = await library_service.get_item(1)
    assert (MetadataIssue.ID_MISMATCH in result.items[0].metadata_issues) is (
        agreement == "mismatching"
    )
    assert detail.catalog_ids == agreement


@pytest.mark.parametrize(
    ("file_duration", "youtube_duration", "expected"),
    [(95, 120, 95), (None, 120, 120), (None, None, None)],
)
async def test_a_theme_is_as_long_as_its_local_file_else_its_video(
    library_service: LibraryService,
    db_session: AsyncSession,
    file_duration: int | None,
    youtube_duration: int | None,
    expected: int | None,
) -> None:
    db_session.add(
        seed_theme(
            MediaItem(
                id=1,
                media_type=MediaType.MOVIE,
                title="Movie",
            ),
            "abcDEF123_4",
            duration=youtube_duration,
            file_hash=None if file_duration is None else "theme-hash",
            file_duration=file_duration,
        )
    )
    await db_session.commit()

    assert (await library_service.get_item(1)).assets.theme.duration == expected


async def test_library_reads_use_cached_theme_state_without_filesystem_access(
    library_service: LibraryService, db_session: AsyncSession, tmp_path: Path
) -> None:
    db_session.add(
        seed_theme(
            MediaItem(
                id=1,
                media_type=MediaType.MOVIE,
                title="Movie",
                folder_path=str(tmp_path),
            ),
            file_hash="theme-hash",
        )
    )
    await db_session.commit()

    # Sync and asset operations own filesystem reconciliation. Even an offline
    # media mount must not delay or mutate the cached state on a library read.
    with patch.object(
        AssetStorage,
        "local_theme_path",
        side_effect=AssertionError("Library reads must not inspect media files"),
    ):
        result = await _listed(library_service)
        item = await library_service.get_item(1)

    assert [entry.id for entry in result.items] == [1]
    assert result.items[0].assets.theme.status == item.assets.theme.status
    theme_file = item.assets.theme.file
    assert theme_file is not None
    assert theme_file.hash == "theme-hash"


async def test_list_items_reports_asset_state_and_filters_by_type(
    library_service: LibraryService, db_session: AsyncSession, tmp_path: Path
) -> None:
    complete_folder = tmp_path / "Complete Movie"
    complete_folder.mkdir()
    (complete_folder / "theme.mp3").write_bytes(b"theme")
    complete = served_item(
        id=1,
        media_type=MediaType.MOVIE,
        title="Complete Movie",
        year=2026,
        tmdb_id=1,
        imdb_id="tt1",
        folder_path=str(complete_folder),
        server_item_id="plex-1",
        library_id="1:movies",
    )
    missing = MediaItem(id=2, media_type=MediaType.SHOW, title="Missing Show")
    missing_hash = served_item(
        id=4,
        media_type=MediaType.MOVIE,
        title="Missing Hash Movie",
        folder_path="/media/movies/Missing Hash Movie",
        server_item_id="plex-4",
    )
    hidden = MediaItem(
        id=3,
        media_type=MediaType.MOVIE,
        title="Hidden Movie",
        server_removed_at=datetime(2026, 1, 1, tzinfo=UTC),
    )
    db_session.add(complete)
    db_session.add(missing)
    db_session.add(missing_hash)
    db_session.add(hidden)
    await db_session.flush()

    seed_asset(
        complete,
        ArtType.POSTER,
        url="https://img.test/poster.jpg",
        file_hash="poster-hash",
    )
    seed_asset(
        complete,
        ArtType.BACKGROUND,
        url="https://img.test/background.jpg",
        file_hash="background-hash",
    )
    seed_theme(
        complete, "abcDEF123_4", title="Theme", duration=120, file_hash="theme-hash"
    )

    # Links are saved but no local file was ever recorded for them.
    select_art(
        missing_hash,
        ServerAsset.POSTER,
        PublicArtUrl("https://img.test/missing-hash-poster.jpg"),
    )
    select_art(
        missing_hash,
        ServerAsset.BACKGROUND,
        PublicArtUrl("https://img.test/missing-hash-background.jpg"),
    )
    seed_theme(missing_hash, "missingHash1", title="Selected Theme", duration=90)

    db_session.add(
        catalog_entry(
            tmdb_id=1,
            poster_url="https://db.test/poster.jpg",
            background_url="https://db.test/background.jpg",
            youtube_id_overturedb="dbTheme1234",
        )
    )
    await db_session.commit()

    result = await _listed(library_service)
    assert [item.title for item in result.items] == [
        "Complete Movie",
        "Missing Hash Movie",
        "Missing Show",
    ]

    rows = {item.title: item for item in result.items}
    assert rows["Complete Movie"].art_status == "complete"
    assert rows["Complete Movie"].assets.theme.status == "complete"
    assert rows["Complete Movie"].catalog_complete is True
    assert rows["Missing Hash Movie"].art_status == "partial"
    assert rows["Missing Hash Movie"].assets.poster.status == "partial"
    assert rows["Missing Hash Movie"].assets.theme.status == "partial"
    assert rows["Missing Show"].art_status == "missing"
    assert rows["Missing Show"].has_folder is False
    assert rows["Missing Show"].tmdb_id is None

    result = await _listed(library_service, media_type=MediaType.MOVIE)
    assert [item.title for item in result.items] == [
        "Complete Movie",
        "Missing Hash Movie",
    ]


async def test_list_items_reports_where_selected_artwork_comes_from(
    library_service: LibraryService, db_session: AsyncSession
) -> None:
    catalog_poster = "https://theposterdb.com/api/assets/1"
    item = MediaItem(id=1, media_type=MediaType.MOVIE, title="Movie", tmdb_id=1)
    unlisted = MediaItem(id=2, media_type=MediaType.MOVIE, title="Unlisted")
    db_session.add_all([item, unlisted])
    await db_session.flush()
    select_art(item, ServerAsset.POSTER, PublicArtUrl(catalog_poster))
    select_art(
        item,
        ServerAsset.BACKGROUND,
        PublicArtUrl("https://image.tmdb.org/t/p/original/background.jpg"),
    )
    select_art(unlisted, ServerAsset.POSTER, PublicArtUrl(catalog_poster))
    db_session.add(
        catalog_entry(
            tmdb_id=1,
            poster_url=catalog_poster,
            background_url="https://assets.fanart.tv/fanart/movies/1/other.jpg",
        )
    )
    await db_session.commit()

    rows = {row.title: row for row in (await _listed(library_service)).items}

    # Matching the OvertureDB entry does not change where the artwork comes from.
    assert rows["Movie"].assets.poster.source == "tpdb"
    assert rows["Movie"].assets.background.source == "tmdb"
    assert rows["Unlisted"].assets.poster.source == "tpdb"
    assert rows["Unlisted"].assets.background.source is None


async def test_list_items_marks_tv_overturedb_complete_only_with_local_seasons(
    library_service: LibraryService, db_session: AsyncSession
) -> None:
    complete_show = MediaItem(
        id=10,
        media_type=MediaType.SHOW,
        title="Complete Show",
        tvdb_id=100,
        folder_path="/tv/Complete Show",
    )
    missing_season_show = MediaItem(
        id=11,
        media_type=MediaType.SHOW,
        title="Missing Season Show",
        tvdb_id=101,
        folder_path="/tv/Missing Season Show",
    )
    no_local_seasons_show = MediaItem(
        id=12,
        media_type=MediaType.SHOW,
        title="No Local Seasons Show",
        tvdb_id=102,
        folder_path="/tv/No Local Seasons Show",
    )
    db_session.add_all(
        [
            complete_show,
            missing_season_show,
            no_local_seasons_show,
            Season(
                id=100,
                media_item_id=10,
                season_num=1,
                episode_count=5,
            ),
            Season(
                id=101,
                media_item_id=10,
                season_num=2,
                episode_count=0,
            ),
            Season(
                id=102,
                media_item_id=11,
                season_num=1,
                episode_count=5,
            ),
            catalog_entry(
                media_type=MediaType.SHOW,
                tvdb_id=100,
                poster_url="https://db.test/show-poster.jpg",
                background_url="https://db.test/show-bg.jpg",
                youtube_id_overturedb="showTheme01",
                seasons={1: "https://db.test/show-s1.jpg"},
            ),
            catalog_entry(
                media_type=MediaType.SHOW,
                tvdb_id=101,
                poster_url="https://db.test/missing-poster.jpg",
                background_url="https://db.test/missing-bg.jpg",
                youtube_id_overturedb="showTheme02",
            ),
            catalog_entry(
                media_type=MediaType.SHOW,
                tvdb_id=102,
                poster_url="https://db.test/no-local-poster.jpg",
                background_url="https://db.test/no-local-bg.jpg",
                youtube_id_overturedb="showTheme03",
            ),
        ]
    )
    await db_session.commit()

    result = await _listed(library_service, media_type=MediaType.SHOW)
    status_by_title = {item.title: item.catalog_complete for item in result.items}

    assert status_by_title == {
        "Complete Show": True,
        "Missing Season Show": False,
        "No Local Seasons Show": False,
    }


async def test_get_seasons_hides_empty_rows(
    library_service: LibraryService, db_session: AsyncSession
) -> None:
    db_session.add(
        MediaItem(id=1, media_type=MediaType.SHOW, title="Show", folder_path="/tv/Show")
    )
    db_session.add(Season(id=10, media_item_id=1, season_num=1, episode_count=2))
    db_session.add(Season(id=11, media_item_id=1, season_num=2, episode_count=0))
    await db_session.commit()

    seasons = await library_service.get_seasons(1)

    assert [season.season_num for season in seasons] == [1]
    assert seasons[0].episode_count == 2


async def test_show_rows_report_season_poster_completeness(
    library_service: LibraryService, db_session: AsyncSession
) -> None:
    """Season-poster state is read from the artwork tables on every request."""
    arted = MediaItem(id=1, media_type=MediaType.SHOW, title="Arted Show")
    unarted = MediaItem(id=2, media_type=MediaType.SHOW, title="Unarted Show")
    db_session.add_all([arted, unarted])
    await db_session.commit()

    for item in (arted, unarted):
        for art_type in (ArtType.POSTER, ArtType.BACKGROUND):
            select_art(
                item,
                art_type.server_asset,
                PublicArtUrl(f"https://img.test/{art_type}.jpg"),
            )
            seed_asset(item, art_type, file_hash="h")
        db_session.add(item)

    arted_season = Season(id=10, media_item_id=1, season_num=1, episode_count=3)
    unarted_season = Season(id=11, media_item_id=2, season_num=1, episode_count=3)
    db_session.add_all([arted_season, unarted_season])
    await db_session.commit()

    select_art(
        arted_season, ServerAsset.SEASON_POSTER, PublicArtUrl("https://img.test/s.jpg")
    )
    seed_asset(arted_season, ArtType.SEASON_POSTER, file_hash="sh")
    db_session.add(arted_season)
    await db_session.commit()

    rows = {item.title: item for item in (await _listed(library_service)).items}

    assert rows["Arted Show"].season_posters_status == "complete"
    assert rows["Arted Show"].art_status == "complete"
    assert rows["Unarted Show"].season_posters_status == "missing"
    assert rows["Unarted Show"].art_status == "partial"


async def test_show_rows_name_their_season_posters_sources_and_narrowest_width(
    library_service: LibraryService, db_session: AsyncSession
) -> None:
    db_session.add(MediaItem(id=1, media_type=MediaType.SHOW, title="Show"))
    first = Season(id=10, media_item_id=1, season_num=1, episode_count=3)
    second = Season(id=11, media_item_id=1, season_num=2, episode_count=3)
    unknown = Season(id=12, media_item_id=1, season_num=3, episode_count=3)
    db_session.add_all([first, second, unknown])
    await db_session.commit()
    seed_asset(
        first,
        ArtType.SEASON_POSTER,
        url="https://image.tmdb.org/t/p/original/a.jpg",
        file_hash="a",
        width=1000,
        height=1500,
    )
    seed_asset(
        second,
        ArtType.SEASON_POSTER,
        upload_hash="b",
        file_hash="b",
        width=600,
        height=900,
    )
    seed_asset(unknown, ArtType.SEASON_POSTER, upload_hash="c")
    db_session.add_all([first, second, unknown])
    await db_session.commit()

    (row,) = (await _listed(library_service)).items

    assert row.season_posters_sources == [ArtSource.TMDB, ArtSource.UPLOAD]
    assert row.season_posters_width == 600


@pytest.mark.parametrize(
    ("tolerance", "expected"),
    [
        (AspectRatioTolerance.STRICT, {"Square Poster", "Square Season"}),
        (AspectRatioTolerance.OFF, set[str]()),
    ],
)
async def test_items_report_incorrect_aspect_ratio_for_the_tolerance_setting(
    library_service: LibraryService,
    db_session: AsyncSession,
    tolerance: AspectRatioTolerance,
    expected: set[str],
) -> None:
    """Posters, backgrounds and season posters share the backend ratio rule."""
    db_session.add(AppSettings(id=1, aspect_ratio_tolerance=tolerance))
    good = MediaItem(id=1, media_type=MediaType.MOVIE, title="Good")
    square = MediaItem(id=2, media_type=MediaType.MOVIE, title="Square Poster")
    unmeasured = MediaItem(id=3, media_type=MediaType.MOVIE, title="Unmeasured")
    show = MediaItem(id=4, media_type=MediaType.SHOW, title="Square Season")
    db_session.add_all([good, square, unmeasured, show])
    season = Season(id=10, media_item_id=4, season_num=1, episode_count=1)
    db_session.add(season)
    await db_session.commit()

    seed_asset(good, ArtType.POSTER, file_hash="g", width=1000, height=1500)
    seed_asset(good, ArtType.BACKGROUND, file_hash="b", width=1920, height=1080)
    seed_asset(square, ArtType.POSTER, file_hash="s", width=1000, height=1000)
    select_art(unmeasured, ServerAsset.POSTER, PublicArtUrl("https://img.test/p.jpg"))
    seed_asset(season, ArtType.SEASON_POSTER, file_hash="p", width=500, height=500)
    db_session.add_all([good, square, unmeasured, season])
    await db_session.commit()

    result = await _listed(library_service)

    assert {
        item.title for item in result.items if item.has_incorrect_aspect_ratio
    } == expected


async def test_deleting_a_media_item_takes_its_seasons_and_artwork_with_it(
    db_session: AsyncSession,
) -> None:
    """Cascading foreign keys, not bookkeeping, keep the database consistent."""
    item = MediaItem(id=1, media_type=MediaType.SHOW, title="Doomed Show")
    db_session.add(item)
    await db_session.commit()

    select_art(item, ServerAsset.POSTER, PublicArtUrl("https://img.test/p.jpg"))
    season = Season(id=10, media_item_id=1, season_num=1, episode_count=1)
    db_session.add_all([item, season])
    await db_session.commit()
    select_art(
        season, ServerAsset.SEASON_POSTER, PublicArtUrl("https://img.test/s.jpg")
    )
    db_session.add(season)
    await db_session.commit()

    await db_session.delete(item)
    await db_session.commit()

    table_queries = {
        "media_items": text("select count(*) from media_items"),
        "seasons": text("select count(*) from seasons"),
        "assets": text("select count(*) from assets"),
    }

    async def count(table: str) -> int:
        conn = await db_session.connection()
        result = await conn.execute(table_queries[table])
        return result.scalar() or 0

    assert await count("media_items") == 0
    assert await count("seasons") == 0
    assert await count("assets") == 0


async def test_image_cache_rejects_paths_outside_root_and_invalid_hashes(
    tmp_path: Path,
) -> None:
    cache = ImageCache(
        tmp_path / "cache", tmp_path / "uploads", workers=ImageWorkers(1)
    )
    root = tmp_path / "library"
    sibling = tmp_path / "library-other"
    root.mkdir()
    sibling.mkdir()
    outside = sibling / "poster.jpg"
    _write_jpeg(outside, 100, 150)

    with pytest.raises(PathTraversalError):
        await cache.import_original(outside, root)

    assert await cache.original("../etc/passwd") is None
    assert await cache.original("not-a-blake3-hash") is None


def _write_jpeg(path: Path, width: int, height: int, color: str = "red") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (width, height), color).save(path, "JPEG")


def _record_file(owner: MediaItem | Season, art_type: ArtType, path: Path) -> str:
    """Record *path* as the slot's scanned file and return its BLAKE3 hash."""
    file_stat = path.stat()
    file_hash = compute_file_hash(path)
    assert file_hash is not None
    seed_asset(
        owner,
        art_type,
        file_hash=file_hash,
        file_mtime_ns=file_stat.st_mtime_ns,
        file_size=file_stat.st_size,
    )
    return file_hash


async def _poster_movie(
    db_session: AsyncSession, folder: Path, *, width: int = 600
) -> str:
    poster = folder / "poster.jpg"
    _write_jpeg(poster, width, width * 3 // 2)
    movie = MediaItem(
        id=1, media_type=MediaType.MOVIE, title="Movie", folder_path=str(folder)
    )
    db_session.add(movie)
    await db_session.flush()
    file_hash = _record_file(movie, ArtType.POSTER, poster)
    await db_session.commit()
    return file_hash


def _response_image(response: ServedFile) -> tuple[str | None, tuple[int, int]]:
    with Image.open(response.path) as image:
        image.load()
        return image.format, image.size


async def test_local_image_display_is_downscaled_to_avif_and_served_from_cache(
    library_service: LibraryService, tmp_path: Path, db_session: AsyncSession
) -> None:
    folder = tmp_path / "Movie"
    file_hash = await _poster_movie(db_session, folder, width=1000)

    response = await library_service.serve_local_image(
        1,
        ArtType.POSTER,
        season_id=None,
        size=ImageSize.DISPLAY,
        version=file_hash,
    )

    assert isinstance(response, ServedFile)
    assert response.media_type == "image/avif"
    assert Path(response.path) == (
        tmp_path / "cache" / "thumbs" / file_hash[:2] / f"{file_hash}.avif"
    )
    assert _response_image(response) == ("AVIF", (400, 600))
    assert response.keep is Keep.FOREVER

    # Once cached, serving never touches the media folder again.
    (folder / "poster.jpg").unlink()
    cached_original = await library_service.serve_local_image(
        1,
        ArtType.POSTER,
        season_id=None,
        size=None,
        version=file_hash,
    )
    assert isinstance(cached_original, ServedFile)
    assert Path(cached_original.path) == (
        tmp_path / "cache" / "originals" / file_hash[:2] / f"{file_hash}.jpg"
    )


async def test_local_image_is_not_cached_for_another_version_or_a_changed_file(
    library_service: LibraryService, tmp_path: Path, db_session: AsyncSession
) -> None:
    folder = tmp_path / "Movie"
    file_hash = await _poster_movie(db_session, folder)

    # Replaced outside Overture before the original was cached: the unverified
    # media-folder file must not be served under the old recorded hash.
    _write_jpeg(folder / "poster.jpg", 640, 960, color="blue")
    with pytest.raises(NotFoundError):
        await library_service.serve_local_image(
            1,
            ArtType.POSTER,
            season_id=None,
            size=ImageSize.DISPLAY,
            version=file_hash,
        )

    # Restore matching file and request with an older version query parameter.
    _write_jpeg(folder / "poster.jpg", 600, 900, color="red")
    stale_url = await library_service.serve_local_image(
        1,
        ArtType.POSTER,
        season_id=None,
        size=ImageSize.DISPLAY,
        version="old",
    )
    assert stale_url.keep is Keep.NEVER


async def test_local_image_serves_cached_original_without_size_and_avif_thumb_with_size(
    library_service: LibraryService, tmp_path: Path, db_session: AsyncSession
) -> None:
    file_hash = await _poster_movie(db_session, tmp_path / "Movie")

    original = await library_service.serve_local_image(
        1, ArtType.POSTER, season_id=None, size=None, version=file_hash
    )
    display = await library_service.serve_local_image(
        1,
        ArtType.POSTER,
        season_id=None,
        size=ImageSize.DISPLAY,
        version=file_hash,
    )

    assert isinstance(original, ServedFile)
    assert original.media_type == "image/jpeg"
    assert Path(original.path).is_relative_to(tmp_path / "cache" / "originals")
    assert original.keep is Keep.FOREVER

    assert isinstance(display, ServedFile)
    assert display.media_type == "image/avif"
    assert Path(display.path).is_relative_to(tmp_path / "cache" / "thumbs")
    assert display.keep is Keep.FOREVER


async def test_a_season_poster_is_found_by_its_season_only(
    library_service: LibraryService, tmp_path: Path, db_session: AsyncSession
) -> None:
    folder = tmp_path / "Movie"
    await _poster_movie(db_session, folder)

    for season_id in (None, 404):
        with pytest.raises(NotFoundError):
            await library_service.serve_local_image(
                1, ArtType.SEASON_POSTER, season_id=season_id, size=None, version=None
            )


async def test_local_image_rejects_an_unreadable_file_when_sized(
    library_service: LibraryService, tmp_path: Path, db_session: AsyncSession
) -> None:
    folder = tmp_path / "Movie"
    file_hash = await _poster_movie(db_session, folder)
    cached_original = (
        tmp_path / "cache" / "originals" / file_hash[:2] / f"{file_hash}.jpg"
    )
    cached_original.parent.mkdir(parents=True, exist_ok=True)
    cached_original.write_bytes(b"not an image")

    with pytest.raises(InvalidRequestError):
        await library_service.serve_local_image(
            1,
            ArtType.POSTER,
            season_id=None,
            size=ImageSize.DISPLAY,
            version=file_hash,
        )


async def test_local_season_poster_is_downscaled_and_cached_while_current(
    library_service: LibraryService, tmp_path: Path, db_session: AsyncSession
) -> None:
    show_folder = tmp_path / "Show"
    season_folder = show_folder / "Season 1"
    season_folder.mkdir(parents=True)
    poster = season_folder / season_poster_candidates(ServerType.PLEX, 1)[0]
    _write_jpeg(poster, 1000, 1500)
    db_session.add(
        MediaItem(
            id=1, media_type=MediaType.SHOW, title="Show", folder_path=str(show_folder)
        )
    )
    season = Season(
        id=10,
        media_item_id=1,
        season_num=1,
        episode_count=1,
        folder_path=str(season_folder),
    )
    db_session.add(season)
    await db_session.flush()
    file_hash = _record_file(season, ArtType.SEASON_POSTER, poster)
    await db_session.commit()

    response = await library_service.serve_local_image(
        1,
        ArtType.SEASON_POSTER,
        season_id=10,
        size=ImageSize.DISPLAY,
        version=file_hash,
    )

    assert response.media_type == "image/avif"
    assert _response_image(response) == ("AVIF", (400, 600))
    assert response.keep is Keep.FOREVER


async def test_catalog_themerrdb_separation_and_completeness(
    library_service: LibraryService, db_session: AsyncSession
) -> None:
    # Item with only themerrdb:
    # catalog_complete should be False, themerrdb True
    item1 = MediaItem(
        id=10, media_type=MediaType.MOVIE, title="Themerr Only Movie", tmdb_id=100
    )
    # Item with overturedb art and theme:
    # catalog_complete should be True, themerrdb False
    item2 = MediaItem(
        id=20, media_type=MediaType.MOVIE, title="Overture Complete Movie", tmdb_id=200
    )
    db_session.add_all([item1, item2])
    await db_session.flush()

    db_session.add_all(
        [
            catalog_entry(
                tmdb_id=100,
                poster_url="https://db.test/p1.jpg",
                background_url="https://db.test/b1.jpg",
                youtube_id_themerrdb="themerrYtId",
            ),
            catalog_entry(
                tmdb_id=200,
                poster_url="https://db.test/p2.jpg",
                background_url="https://db.test/b2.jpg",
                youtube_id_overturedb="overtureYtId",
            ),
        ]
    )
    await db_session.commit()

    result = await _listed(library_service, media_type=MediaType.MOVIE)
    by_title = {item.title: item for item in result.items}

    t1 = by_title["Themerr Only Movie"]
    assert t1.catalog_complete is False
    assert t1.catalog_themerrdb is True

    t2 = by_title["Overture Complete Movie"]
    assert t2.catalog_complete is True
    assert t2.catalog_themerrdb is False


async def test_another_titles_entry_flags_ids_but_makes_no_title_complete(
    library_service: LibraryService, db_session: AsyncSession
) -> None:
    # The server gave The Matrix the IMDb ID of Reloaded, which OvertureDB has.
    db_session.add(
        MediaItem(
            id=10,
            media_type=MediaType.MOVIE,
            title="The Matrix",
            tmdb_id=603,
            imdb_id="tt0234215",
        )
    )
    await db_session.flush()
    db_session.add(
        catalog_entry(
            tmdb_id=604,
            imdb_id="tt0234215",
            poster_url="https://db.test/p.jpg",
            background_url="https://db.test/b.jpg",
            youtube_id_overturedb="overtureYtId",
            youtube_id_themerrdb="themerrYtId",
        )
    )
    await db_session.commit()

    [row] = (await _listed(library_service, media_type=MediaType.MOVIE)).items
    detail = await library_service.get_item(10)

    assert MetadataIssue.ID_MISMATCH in row.metadata_issues
    assert row.catalog_complete is False
    assert row.catalog_themerrdb is False
    assert detail.catalog_ids == "mismatching"
    # Its detail opens no entry: an edit there would be another title's.
    assert detail.catalog_entry_key is None
    assert detail.youtube_id_overturedb is None


IMAGE = png_header(2, 3)


class ArtServer:
    """A media server that serves item art."""

    def __init__(self) -> None:
        self.art_requests: list[tuple[str, ArtType, ImageSize | None]] = []

    async def item_image_url(
        self, server_item_id: str, art_type: ArtType, size: ImageSize | None
    ) -> str:
        self.art_requests.append((server_item_id, art_type, size))
        return f"https://plex.test/{server_item_id}"


def _service(
    database: Database, server: ArtServer, images: RemoteImages | None = None
) -> LibraryService:
    return LibraryService(
        database=database,
        downloads=cast("DownloadQueue", None),
        publisher=NullEventPublisher(),
        asset_storage=cast("AssetStorage", None),
        image_cache=unused(ImageCache),
        provider_registry=NoopProviderRegistry(server),
        images=images or unused(RemoteImages),
    )


async def _add_items(database: Database, *items: MediaItem) -> None:
    async with database.write_session() as session:
        session.add_all(items)


async def _record(database: Database, *sections: ServerSection) -> None:
    async with database.write_session() as session:
        await LibraryRepository(session).record(TEST_SERVER_ID, sections, utc_now())


async def test_libraries_are_the_ones_the_last_sync_recorded_with_their_counts(
    database: Database,
) -> None:
    await _record(
        database,
        ServerSection("2", "Kids Movies", MediaType.MOVIE, library_id="1:2"),
        ServerSection("1", "Classic Movies", MediaType.MOVIE, library_id="1:1"),
        ServerSection("3", "Empty", MediaType.MOVIE, library_id="1:3"),
        ServerSection("5", "Shows", MediaType.SHOW, library_id="1:5"),
    )
    await _add_items(
        database,
        served_item(
            id=1,
            media_type=MediaType.MOVIE,
            title="A",
            server_item_id="s1",
            library_id="1:1",
        ),
        served_item(
            id=2,
            media_type=MediaType.MOVIE,
            title="B",
            server_item_id="s2",
            library_id="1:1",
        ),
        served_item(
            id=3,
            media_type=MediaType.MOVIE,
            title="C",
            server_item_id="s3",
            library_id="1:2",
        ),
        # A library the server no longer lists is not offered.
        served_item(
            id=4,
            media_type=MediaType.MOVIE,
            title="D",
            server_item_id="s4",
            library_id="1:9",
        ),
        served_item(
            id=5,
            media_type=MediaType.SHOW,
            title="E",
            server_item_id="s5",
            library_id="1:5",
        ),
        served_item(
            id=6,
            media_type=MediaType.MOVIE,
            title="Gone",
            server_item_id="s6",
            library_id="1:1",
            server_removed_at=datetime(2026, 1, 1, tzinfo=UTC),
        ),
    )

    # Recorded, so named while the server cannot be reached.
    libraries = await _service(database, ArtServer()).get_libraries(MediaType.MOVIE)

    assert [(row.id, row.title, row.count) for row in libraries] == [
        ("1:1", "Classic Movies", 2),
        ("1:3", "Empty", 0),
        ("1:2", "Kids Movies", 1),
    ]


async def test_libraries_list_movies_first_then_by_title(database: Database) -> None:
    await _record(
        database,
        ServerSection("1", "Anime", MediaType.SHOW, library_id="1:1"),
        ServerSection("2", "Movies", MediaType.MOVIE, library_id="1:2"),
        ServerSection("3", "Kids Movies", MediaType.MOVIE, library_id="1:3"),
    )

    libraries = await _service(database, ArtServer()).get_libraries(None)

    assert [row.title for row in libraries] == ["Kids Movies", "Movies", "Anime"]


async def test_item_provider_art_is_proxied_by_its_server_id(
    database: Database,
) -> None:
    server, images = ArtServer(), static_images(IMAGE)
    await _add_items(
        database,
        served_item(id=1, media_type=MediaType.MOVIE, title="A", server_item_id="s1"),
        MediaItem(id=2, media_type=MediaType.MOVIE, title="B"),
    )
    library = _service(database, server, images)

    response = await library.proxy_item_provider_art(
        1, ArtType.POSTER, None, ImageSize.DISPLAY
    )

    assert response.content == IMAGE
    assert server.art_requests == [("s1", ArtType.POSTER, ImageSize.DISPLAY)]
    assert images.requested_urls == ["https://plex.test/s1"]
    for item_id, art_type, kind in (
        (1, ArtType.SEASON_POSTER, InvalidRequestError),
        (2, ArtType.POSTER, NotFoundError),
        (404, ArtType.POSTER, NotFoundError),
    ):
        with pytest.raises(kind):
            await library.proxy_item_provider_art(item_id, art_type, None, None)


async def test_season_provider_art_is_proxied_by_the_season_server_id(
    database: Database,
) -> None:
    server, images = ArtServer(), static_images(IMAGE)
    await _add_items(
        database,
        served_item(id=1, media_type=MediaType.SHOW, title="A", server_item_id="s1"),
    )
    async with database.write_session() as session:
        session.add(Season(id=10, media_item_id=1, season_num=2))
        await session.flush()
        session.add(SeasonCopy(season_id=10, server_id=1, server_item_id="s1-2"))
    library = _service(database, server, images)

    await library.proxy_item_provider_art(1, ArtType.SEASON_POSTER, 10, None)

    assert server.art_requests == [("s1-2", ArtType.SEASON_POSTER, None)]
    assert images.requested_urls == ["https://plex.test/s1-2"]
    with pytest.raises(NotFoundError):
        await library.proxy_item_provider_art(1, ArtType.SEASON_POSTER, 11, None)


async def test_an_item_record_names_its_copies(
    database: Database,
) -> None:
    async with database.write_session() as session:
        session.add(
            served_item(
                id=1, media_type=MediaType.MOVIE, title="Film", server_item_id="m1"
            )
        )

    record = await _service(database, ArtServer()).item_record(1)

    assert [(row.table, row.title) for row in record.stored] == [
        ("media_items", "Media item 1"),
        ("media_item_copies", f"Copy in {TEST_SERVER.title} · 1"),
    ]


async def test_an_item_record_holds_every_row_it_owns_apart_from_what_is_derived(
    database: Database,
) -> None:
    async with database.write_session() as session:
        show = MediaItem(id=1, media_type=MediaType.SHOW, title="Show")
        session.add(show)
        await session.flush()
        season = Season(media_item_id=1, season_num=1, title="Season 1")
        session.add(season)
        await session.flush()
        select_art(season, ServerAsset.SEASON_POSTER, PublicArtUrl("https://x/s1.jpg"))
        select_art(show, ServerAsset.POSTER, PublicArtUrl("https://x/p.jpg"))
        session.add(MediaCollection(id=5, title="Saga"))
        await session.flush()
        session.add(MediaCollectionMember(collection_id=5, media_item_id=1))

    record = await _service(database, ArtServer()).item_record(1)

    # Each row is followed by the rows referring to it; link rows add nothing.
    assert [(row.table, row.title) for row in record.stored] == [
        ("media_items", "Media item 1"),
        ("seasons", "Season 1"),
        ("assets", "Season 1 poster"),
        ("assets", "Poster"),
    ]
    assert record.stored[0].values["title"] == "Show"
    # The asset rows already show what the read model's assets copy.
    assert "assets" not in record.derived
    assert "art_status" in record.derived
    assert not record.derived.keys() & record.stored[0].values.keys()


def test_record_rows_name_the_asset_and_server_a_delivery_is_on() -> None:
    rows: list[tuple[str, dict[str, JsonValue]]] = [
        ("media_items", {"id": 1, "title": "Ali G"}),
        ("assets", {"id": 3, "kind": "background", "season_id": None}),
        ("asset_deliveries", {"asset_id": 3, "server_id": 6}),
        ("asset_deliveries", {"asset_id": 3, "server_id": None}),
        ("collection_rules", {"id": 19}),
        ("collection_copies", {"id": 2, "server_id": 6}),
        ("collection_libraries", {"library_id": "6:films"}),
    ]

    record = database_record(
        rows,
        StatusResponse(status=Status.OK),
        libraries={"6:films": "Films"},
        servers={6: "Jellyfin"},
    )

    assert [row.title for row in record.stored] == [
        "Media item 1",
        "Background",
        "Background on Jellyfin",
        "Background file in the media folder",
        "Collection rule 19",
        "Copy on Jellyfin",
        "Members in Films",
    ]


async def test_the_list_is_built_once_until_a_write_commits(
    library_service: LibraryService,
    db_session: AsyncSession,
    database: Database,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db_session.add(MediaItem(id=1, media_type=MediaType.MOVIE, title="Heat"))
    await db_session.commit()
    built = 0
    summaries = library_module.list_library_summaries

    async def counted(db: AsyncSession, media_type: MediaType | None) -> Any:
        nonlocal built
        built += 1
        return await summaries(db, media_type)

    monkeypatch.setattr(library_module, "list_library_summaries", counted)

    # Reloads arriving together share one build, and a later one reuses it.
    first, second = await asyncio.gather(
        _listed(library_service), _listed(library_service)
    )
    assert [item.title for item in (await _listed(library_service)).items] == ["Heat"]
    assert first == second
    assert built == 1

    async with database.write_session() as session:
        session.add(MediaItem(id=2, media_type=MediaType.MOVIE, title="Ronin"))

    assert [item.title for item in (await _listed(library_service)).items] == [
        "Heat",
        "Ronin",
    ]
    assert built == 2


async def test_a_deleted_title_goes_with_its_downloads_and_its_files_stay(
    tmp_path: Path, *, database: Database, app_config: Settings
) -> None:
    folder = tmp_path / "Movie"
    folder.mkdir()
    (folder / "poster.jpg").write_bytes(b"poster")
    publisher = RecordingPublisher()
    runtime = make_runtime(
        config_dir=tmp_path / "config",
        database=database,
        app_config=app_config,
        events=publisher,
        downloads=make_downloads(
            publisher,
            provider_registry=NoopProviderRegistry(),
            asset_storage=AssetStorage(app_config=app_config),
            images=unused(RemoteImages),
            youtube_resolver=unused(YouTubeResolver),
            app_config=app_config,
            database=database,
        ).queue,
    )
    async with database.write_session() as session:
        session.add(
            served_item(
                id=1,
                media_type=MediaType.MOVIE,
                title="Movie",
                folder_path=str(folder),
                server_item_id="srv-1",
            )
        )
        queued = runtime.downloads.queue_job(
            session,
            JobTarget(ServerAsset.THEME, "abcDEF123_4", media_item_id=1),
            "Movie",
        )

    await runtime.library.remove_items(ItemIds(item_ids=[1]))

    async with database.read_session() as session:
        assert await session.get(MediaItem, 1) is None
    assert queued.download.ended.done()
    assert (folder / "poster.jpg").read_bytes() == b"poster"
    assert publisher.payloads("library.items.removed") == [{"item_ids": [1]}]


async def test_local_image_rejects_a_file_that_is_no_image(
    library_service: LibraryService, tmp_path: Path, db_session: AsyncSession
) -> None:
    folder = tmp_path / "Movie"
    file_hash = await _poster_movie(db_session, folder)
    (folder / "poster.jpg").write_bytes(b"not an image")

    with pytest.raises(InvalidRequestError, match="Unreadable image"):
        await library_service.serve_local_image(
            1, ArtType.POSTER, season_id=None, size=None, version=file_hash
        )


async def test_a_season_poster_that_went_while_it_was_read_is_not_found(
    library_service: LibraryService,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    database: Database,
) -> None:
    folder = tmp_path / "Show"
    poster = folder / "season01-poster.jpg"
    _write_jpeg(poster, 600, 900)
    async with database.write_session() as session:
        session.add(
            MediaItem(
                id=1, media_type=MediaType.SHOW, title="Show", folder_path=str(folder)
            )
        )
        season = Season(id=5, media_item_id=1, season_num=1)
        file_hash = _record_file(season, ArtType.SEASON_POSTER, poster)
        session.add(season)

    async def unreadable(*_args: object) -> None:
        raise FileNotFoundError

    monkeypatch.setattr(ImageCache, "import_original", unreadable)

    with pytest.raises(NotFoundError):
        await library_service.serve_local_image(
            1, ArtType.SEASON_POSTER, season_id=5, size=None, version=file_hash
        )
