"""Theme search, selection and clearing through the owning service."""

lazy from collections.abc import Callable, Sequence
lazy from functools import partial
lazy from pathlib import Path
lazy from typing import Any, override

lazy import pytest
lazy from sqlmodel.ext.asyncio.session import AsyncSession

lazy from overture.catalog_contract.contract import is_object
lazy from overture.config import Settings
lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.models.settings import AppSettings
lazy from overture.db.session import Database
lazy from overture.domain import MediaType
lazy from overture.runtime import RuntimeServices
lazy from overture.schemas.removal import AssetRemoval
lazy from overture.schemas.themes import (
    MAX_SEARCH_RESULTS,
    SearchRequest,
    ThemeSearchResult,
)
lazy from overture.services import themes
lazy from overture.services.downloads.youtube import YouTubeResolver
lazy from overture.services.servers.images import RemoteImages
lazy from overture.services.storage.assets import AssetStorage
lazy from overture.utils.errors import NotFoundError, UpstreamError
lazy from tests.helpers.factories import seed_theme, theme_file_hash, theme_of
lazy from tests.helpers.media_servers import served_item
lazy from tests.helpers.runtime_helpers import (
    NoopProviderRegistry,
    NoopYoutube,
    RecordingPublisher,
    database_for,
    delete_before_announcing,
    make_downloads,
    make_runtime,
    one_session,
    unused,
)


@pytest.fixture
def runtime_of(
    app_config: Settings, database: Database
) -> Callable[..., RuntimeServices]:
    return partial(make_runtime, app_config=app_config, database=database)


class FoundVideos(NoopYoutube):
    """YouTube finding the same videos for every search, and recording each."""

    def __init__(self, videos: list[ThemeSearchResult]) -> None:
        super().__init__()
        self._videos = videos
        #: The limit of each search, and whether it would wait out a pause.
        self.searches: list[tuple[int, bool]] = []

    @override
    async def search(
        self,
        query: str = "",
        limit: int = 10,
        video_ids: Sequence[str] | None = None,
        *,
        wait: bool = True,
    ) -> list[ThemeSearchResult]:
        self.searches.append((limit, wait))
        return self._videos


async def test_theme_search_filters_by_settings_duration(
    runtime_of: Callable[..., RuntimeServices], tmp_path: Path, db_session: AsyncSession
) -> None:
    db_session.add(AppSettings(id=1, min_duration_seconds=30, max_duration_seconds=90))
    await db_session.commit()

    youtube = FoundVideos(
        [
            ThemeSearchResult(id="short", title="Short", duration=10),
            ThemeSearchResult(id="ok", title="OK", duration=60),
            ThemeSearchResult(id="long", title="Long", duration=300),
        ]
    )
    runtime = runtime_of(config_dir=tmp_path, youtube=youtube)

    result = await runtime.themes.search(
        SearchRequest(query="theme", limit=3),
    )

    assert [item.id for item in result.results] == ["ok"]
    assert result.results[0].duration == 60
    # Someone is waiting on the answer, so a rate-limit pause fails it at once.
    assert youtube.searches == [(MAX_SEARCH_RESULTS, False)]


async def test_theme_search_fills_its_limit_with_videos_within_the_limits(
    runtime_of: Callable[..., RuntimeServices], tmp_path: Path, db_session: AsyncSession
) -> None:
    db_session.add(AppSettings(id=1, min_duration_seconds=30, max_duration_seconds=90))
    await db_session.commit()

    # Most of the first videos are too long; the rest fit.
    youtube = FoundVideos(
        [
            ThemeSearchResult(id=f"v{index:09d}", title="V", duration=duration)
            for index, duration in enumerate([300] * 8 + [60] * 10)
        ]
    )
    runtime = runtime_of(config_dir=tmp_path, youtube=youtube)

    result = await runtime.themes.search(SearchRequest(query="theme", limit=4))

    assert youtube.searches == [(MAX_SEARCH_RESULTS, False)]
    assert [item.id for item in result.results] == [
        f"v{index:09d}" for index in range(8, 12)
    ]


async def test_theme_search_explicit_video_ids_bypass_duration_limits(
    runtime_of: Callable[..., RuntimeServices], tmp_path: Path, db_session: AsyncSession
) -> None:
    db_session.add(AppSettings(id=1, min_duration_seconds=30, max_duration_seconds=90))
    await db_session.commit()

    youtube = FoundVideos(
        [
            ThemeSearchResult(id="short_vid12", title="Short", duration=10),
            ThemeSearchResult(id="curated_sho", title="Curated", duration=15),
            ThemeSearchResult(id="ok_video_12", title="OK", duration=60),
        ]
    )
    runtime = runtime_of(config_dir=tmp_path, youtube=youtube)

    result = await runtime.themes.search(
        SearchRequest(query="theme", limit=3, video_ids=["curated_sho"]),
    )

    assert [item.id for item in result.results] == ["curated_sho", "ok_video_12"]


async def test_theme_download_creates_job_and_reuses_existing(
    runtime_of: Callable[..., RuntimeServices],
    tmp_path: Path,
    db_session: AsyncSession,
    *,
    app_config: Settings,
) -> None:
    database = database_for(one_session(db_session))
    downloads = make_downloads(
        runtime_of(config_dir=tmp_path).events,
        provider_registry=NoopProviderRegistry(),
        asset_storage=AssetStorage(app_config=app_config),
        images=unused(RemoteImages),
        youtube_resolver=unused(YouTubeResolver),
        app_config=app_config,
        database=database,
    ).queue
    runtime = runtime_of(config_dir=tmp_path, downloads=downloads)
    db_session.add(
        MediaItem(
            id=1, media_type=MediaType.MOVIE, title="Movie", folder_path="/media/Movie"
        )
    )
    await db_session.commit()

    first = await runtime.themes.select(1, "abcDEF123_4")
    second = await runtime.themes.select(1, "abcDEF123_4")

    assert first.selection.status == "enqueued"
    assert first.item.id == 1
    assert second.selection.job_id == first.selection.job_id
    assert second.selection.status == "existing"


async def test_theme_clear_forgets_the_selection_keeps_the_file_and_broadcasts(
    runtime_of: Callable[..., RuntimeServices], db_session: AsyncSession, tmp_path: Path
) -> None:
    refreshed: list[str] = []
    publisher = RecordingPublisher()

    class Provider:
        async def refresh_item(self, item_id: str, **_: object) -> None:
            refreshed.append(item_id)

    media_folder = tmp_path / "Movie"
    media_folder.mkdir()
    theme_path = media_folder / "theme.mp3"
    theme_path.write_bytes(b"theme")
    item = served_item(
        id=1,
        media_type=MediaType.MOVIE,
        title="Movie",
        folder_path=str(media_folder),
        server_item_id="plex-1",
    )
    db_session.add(item)
    await db_session.flush()
    seed_theme(item, "abcDEF123_4", title="Theme", duration=120, file_hash="theme-hash")
    await db_session.commit()

    runtime = runtime_of(
        config_dir=tmp_path,
        events=publisher,
        provider_registry=NoopProviderRegistry(Provider()),
    )

    await runtime.themes.remove(1, AssetRemoval())

    db_session.expire_all()
    item = await db_session.get(MediaItem, 1)
    assert item is not None
    assert theme_of(item).youtube_id is None
    assert theme_of(item).youtube_title is None
    assert theme_of(item).youtube_duration is None
    assert theme_of(item).provenance_cleared is True
    assert theme_of(item).youtube_id_source is None
    assert theme_file_hash(item) == "theme-hash"
    assert theme_path.read_bytes() == b"theme"
    # Only the selection changed; nothing on disk or on the server did.
    assert refreshed == []
    assert len(publisher.events) == 1
    assert publisher.events[0][0] == "library.item.upserted"
    payload = publisher.events[0][1]
    assert is_object(payload)
    item_payload = payload["item"]
    assert is_object(item_payload)
    assert item_payload["id"] == 1


async def test_theme_download_missing_item_returns_404(
    runtime_of: Callable[..., RuntimeServices],
    tmp_path: Path,
) -> None:
    runtime = runtime_of(config_dir=tmp_path)
    with pytest.raises(NotFoundError):
        await runtime.themes.select(404, "abcDEF123_4")


async def test_a_video_youtube_cannot_describe_is_still_selectable(
    runtime_of: Callable[..., RuntimeServices],
    tmp_path: Path,
) -> None:
    class Paused(NoopYoutube):
        @override
        async def search(self, *_args: object, **_kwargs: object) -> Any:
            raise UpstreamError("YouTube is rate limiting requests")

    runtime = runtime_of(config_dir=tmp_path, youtube=Paused())

    assert await runtime.themes.video_metadata("abcdefghijk") is None


async def test_a_title_deleted_while_its_theme_is_chosen_is_not_found(
    runtime_of: Callable[..., RuntimeServices],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    database: Database,
) -> None:
    delete_before_announcing(monkeypatch, themes, database)
    async with database.write_session() as session:
        session.add(MediaItem(id=1, media_type=MediaType.MOVIE, title="Movie"))
    runtime = runtime_of(config_dir=tmp_path)

    with pytest.raises(NotFoundError, match="Item not found"):
        await runtime.themes.select(1, "abcdefghijk")
