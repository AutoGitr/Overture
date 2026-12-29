"""Coverage for artwork service helpers, proxying, clear/match orchestration."""

lazy import asyncio
lazy from collections.abc import Callable
lazy from functools import partial
lazy from types import SimpleNamespace
lazy from typing import Any

lazy import httpx2
lazy import pytest
lazy from pydantic import SecretStr
lazy from sqlmodel.ext.asyncio.session import AsyncSession

lazy from overture.config import Settings
lazy from overture.db.ledger import read_asset
lazy from overture.db.models.media_item_copy import SeasonCopy
lazy from overture.db.models.season import Season
lazy from overture.db.models.settings import SETTINGS_ROW_ID, AppSettings
lazy from overture.db.session import Database
lazy from overture.domain import ArtSource, ArtType, MediaType, ServerAsset, ServerType
lazy from overture.integrations.tmdb import TMDBClient
lazy from overture.integrations.tmdb_wire import ImageRecord, ImagesAnswer
lazy from overture.media_servers.registry import ProviderRegistry
lazy from overture.repositories.seasons import SeasonRepository
lazy from overture.schemas.art import ArtCandidate, SaveArtRequest
lazy from overture.schemas.removal import AssetRemoval
lazy from overture.services.art import choice
lazy from overture.services.art import service as module
lazy from overture.services.art.candidates import ArtCandidates, in_source_order
lazy from overture.services.art.choice import ArtSelection, ArtSelector
lazy from overture.services.art.match import ArtMatch
lazy from overture.services.art.matcher import ArtMatcher
lazy from overture.services.art.service import ArtService
lazy from overture.services.downloads.queue import DownloadQueue
lazy from overture.services.downloads.youtube import YouTubeResolver
lazy from overture.services.image_workers import ImageWorkers
lazy from overture.services.removal import AssetRemover
lazy from overture.services.servers.images import RemoteImages
lazy from overture.services.storage.assets import AssetStorage
lazy from overture.services.storage.image_cache import ImageCache
lazy from overture.utils import image_fetch
lazy from overture.utils.errors import (
    InvalidRequestError,
    NotFoundError,
    UnavailableError,
)
lazy from overture.utils.time import utc_now
lazy from overture.ws.events import EventPublisher
lazy from tests.helpers.factories import (
    file_hash_of,
    file_of,
    make_season,
)
lazy from tests.helpers.media_servers import TEST_SERVER_ID, make_item
lazy from tests.helpers.mediux import no_mediux
lazy from tests.helpers.runtime_helpers import (
    NoopProviderRegistry,
    RecordingPublisher,
    StaticImages,
    art_service,
    database_for,
    idle_downloads,
    make_downloads,
    make_local_assets,
    one_session,
    row_id,
    unused,
)
lazy from tests.helpers.waits import HANG_GUARD


def _art_matcher(
    monkeypatch: pytest.MonkeyPatch,
    *,
    app_config: Settings,
    database: Database,
) -> tuple[ArtMatcher, list[dict[str, Any]]]:
    matcher = ArtMatcher(
        image_workers=ImageWorkers(app_config.IMAGE_WORKERS),
        local_assets=make_local_assets(
            app_config=app_config,
            database=database,
            asset_storage=AssetStorage(app_config=app_config),
        ),
        provider_registry=NoopProviderRegistry(),
        candidates=unused(ArtCandidates),
        images=unused(RemoteImages),
        database=database,
        compare_concurrency=2,
    )
    calls: list[dict[str, Any]] = []

    async def fake_match_item_art(**kwargs: Any) -> ArtMatch:
        calls.append(kwargs)
        return ArtMatch(None)

    monkeypatch.setattr(matcher, "match_item_art", fake_match_item_art)
    return matcher, calls


def _download_service(*, app_config: Settings, database: Database) -> DownloadQueue:
    return make_downloads(
        unused(EventPublisher),
        provider_registry=NoopProviderRegistry(),
        asset_storage=AssetStorage(app_config=app_config),
        images=unused(RemoteImages),
        image_cache=unused(ImageCache),
        youtube_resolver=unused(YouTubeResolver),
        app_config=app_config,
        database=database,
    ).queue


def _art_service(
    *,
    app_config: Settings,
    database: Database,
    matcher: ArtMatcher | None = None,
    downloads: DownloadQueue | None = None,
    publisher: RecordingPublisher | None = None,
    provider_registry: ProviderRegistry | None = None,
    tmdb_client: Any | None = None,
    images: RemoteImages | None = None,
) -> ArtService:
    registry = provider_registry or NoopProviderRegistry()
    return art_service(
        app_config=app_config,
        database=database,
        asset_storage=AssetStorage(app_config=app_config),
        matcher=matcher or unused(ArtMatcher),
        downloads=downloads
        or _download_service(app_config=app_config, database=database),
        publisher=publisher or RecordingPublisher(),
        candidates=ArtCandidates(
            database=database,
            provider_registry=registry,
            tmdb_client=tmdb_client or unused(TMDBClient),
            mediux=no_mediux(),
            app_config=app_config,
        ),
        images=images or unused(RemoteImages),
        image_cache=unused(ImageCache),
        remover=AssetRemover(
            asset_storage=AssetStorage(app_config=app_config),
            provider_registry=registry,
            database=database,
        ),
    )


# --- art_owner ------------------------------------------------


@pytest.fixture
def make_service(app_config: Settings, database: Database) -> Callable[..., ArtService]:
    return partial(_art_service, app_config=app_config, database=database)


async def test_art_target_returns_item_for_poster_and_background(
    db_session: AsyncSession,
) -> None:
    item = make_item(id=1)
    assert (
        await SeasonRepository(db_session).art_owner(item, ArtType.POSTER, None) is item
    )
    assert (
        await SeasonRepository(db_session).art_owner(item, ArtType.BACKGROUND, None)
        is item
    )


async def test_art_target_returns_none_for_season_poster_without_season_id(
    db_session: AsyncSession,
) -> None:
    item = make_item(id=1)
    assert (
        await SeasonRepository(db_session).art_owner(item, ArtType.SEASON_POSTER, None)
        is None
    )


async def test_art_target_looks_up_season_for_season_poster(
    db_session: AsyncSession,
) -> None:
    item = make_item(
        id=None, media_type=MediaType.SHOW, server_item_id="s1", library_id="1:l1"
    )
    db_session.add(item)
    await db_session.commit()
    season = make_season(id=None, media_item_id=item.id)
    db_session.add(season)
    await db_session.commit()

    target = await SeasonRepository(db_session).art_owner(
        item, ArtType.SEASON_POSTER, season.id
    )
    assert target is not None
    assert target.id == season.id


async def test_art_target_rejects_a_season_owned_by_another_item(
    db_session: AsyncSession,
) -> None:
    requested_item = make_item(id=None, media_type=MediaType.SHOW)
    other_item = make_item(id=None, media_type=MediaType.SHOW)
    db_session.add_all([requested_item, other_item])
    await db_session.flush()
    season = make_season(id=None, media_item_id=other_item.id)
    db_session.add(season)
    await db_session.commit()

    assert (
        await SeasonRepository(db_session).art_owner(
            requested_item,
            ArtType.SEASON_POSTER,
            season.id,
        )
        is None
    )


# --- clear_art / clear_all_art / match_art (DB-backed orchestration) --------------


async def test_clear_art_raises_404_for_missing_item(
    make_service: Callable[..., ArtService],
) -> None:
    service = make_service(publisher=RecordingPublisher())
    with pytest.raises(NotFoundError):
        await service.remove(99999, ArtType.POSTER, AssetRemoval())


async def test_clear_art_forgets_the_selection_keeps_file_facts_and_broadcasts(
    make_service: Callable[..., ArtService], db_session: AsyncSession
) -> None:
    item = make_item(
        id=None,
        server_item_id="s1",
        library_id="1:l1",
        art={
            "poster": {
                "url": "https://x/p.jpg",
                "file_hash": "h",
                "fingerprint": "p",
            }
        },
    )
    db_session.add(item)
    await db_session.commit()

    publisher = RecordingPublisher()
    service = make_service(publisher=publisher)
    await service.remove(row_id(item), ArtType.POSTER, AssetRemoval())

    await db_session.refresh(item)
    poster = read_asset(item, ServerAsset.POSTER)
    assert poster.url is None
    assert file_hash_of(poster) == "h"
    assert file_of(poster).fingerprint == "p"
    assert publisher.events[0][0] == "library.item.upserted"


async def test_clear_all_art_raises_404_for_missing_item(
    make_service: Callable[..., ArtService],
) -> None:
    service = make_service(publisher=RecordingPublisher())
    with pytest.raises(NotFoundError):
        await service.remove(99999, "art", AssetRemoval())


async def test_clear_all_art_forgets_item_and_season_selections(
    make_service: Callable[..., ArtService], db_session: AsyncSession
) -> None:
    item = make_item(
        id=None,
        media_type=MediaType.SHOW,
        server_item_id="s1",
        library_id="1:l1",
        art={
            "poster": {"url": "https://x/p.jpg", "file_hash": "p"},
            "background": {"url": "https://x/bg.jpg", "file_hash": "b"},
        },
    )
    db_session.add(item)
    await db_session.commit()
    season = make_season(
        id=None,
        media_item_id=item.id,
        art={
            "season_poster": {
                "url": "https://x/season.jpg",
                "file_hash": "hash",
            }
        },
    )
    db_session.add(season)
    await db_session.commit()

    publisher = RecordingPublisher()
    service = make_service(publisher=publisher)
    await service.remove(row_id(item), "art", AssetRemoval())

    await db_session.refresh(item)
    await db_session.refresh(season)
    assert read_asset(item, ServerAsset.POSTER).url is None
    assert read_asset(item, ServerAsset.BACKGROUND).url is None
    assert read_asset(season, ServerAsset.SEASON_POSTER).url is None
    assert file_hash_of(read_asset(season, ServerAsset.SEASON_POSTER)) == "hash"
    assert file_hash_of(read_asset(item, ServerAsset.POSTER)) == "p"
    assert file_hash_of(read_asset(item, ServerAsset.BACKGROUND)) == "b"


async def test_match_art_raises_404_for_missing_item(
    make_service: Callable[..., ArtService],
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    *,
    app_config: Settings,
) -> None:
    database = database_for(one_session(db_session))
    matcher, _calls = _art_matcher(
        monkeypatch, app_config=app_config, database=database
    )
    service = make_service(matcher=matcher, publisher=RecordingPublisher())
    with pytest.raises(NotFoundError):
        await service.match(
            item_id=99999,
            art_type=ArtType.POSTER,
            threshold=5,
            season_id=None,
        )


async def test_match_art_refuses_at_once_while_an_image_host_is_paused(
    make_service: Callable[..., ArtService],
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    *,
    app_config: Settings,
) -> None:
    database = database_for(one_session(db_session))
    matcher, calls = _art_matcher(monkeypatch, app_config=app_config, database=database)
    service = make_service(matcher=matcher, publisher=RecordingPublisher())
    image_fetch.IMAGE_HOST_PAUSES.limited("theposterdb.com")
    with pytest.raises(UnavailableError) as exc_info:
        await service.match(item_id=1, art_type=ArtType.POSTER, threshold=5)
    assert str(exc_info.value).startswith(
        "theposterdb.com is rate limiting requests; try again in "
    )
    assert calls == []


async def test_match_art_updates_item_timestamp_and_broadcasts(
    make_service: Callable[..., ArtService],
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    *,
    app_config: Settings,
) -> None:
    item = make_item(id=None, server_item_id="s1", library_id="1:l1")
    db_session.add(item)
    await db_session.commit()

    database = database_for(one_session(db_session))
    publisher = RecordingPublisher()
    matcher, _calls = _art_matcher(
        monkeypatch, app_config=app_config, database=database
    )
    service = make_service(matcher=matcher, publisher=publisher)

    response = await service.match(
        item_id=row_id(item),
        art_type=ArtType.POSTER,
        threshold=5,
        season_id=None,
    )

    assert response.matches == []
    await db_session.refresh(item)
    assert item.last_matched_at is not None
    assert publisher.events[0][0] == "library.item.upserted"


async def test_match_art_updates_season_timestamp_for_season_poster(
    make_service: Callable[..., ArtService],
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    *,
    app_config: Settings,
) -> None:
    item = make_item(
        id=None, media_type=MediaType.SHOW, server_item_id="s1", library_id="1:l1"
    )
    db_session.add(item)
    await db_session.commit()
    season = make_season(id=None, media_item_id=item.id)
    db_session.add(season)
    await db_session.commit()

    database = database_for(one_session(db_session))
    matcher, calls = _art_matcher(monkeypatch, app_config=app_config, database=database)
    service = make_service(matcher=matcher, publisher=RecordingPublisher())
    await service.match(
        item_id=row_id(item),
        art_type=ArtType.SEASON_POSTER,
        threshold=5,
        season_id=season.id,
    )

    await db_session.refresh(season)
    assert season.last_matched_at is not None
    assert calls[0]["include_overturedb"] is True


# --- save_art guard clauses (no network required) ----------------------------------


async def test_save_art_rejects_unsupported_image_format(
    make_service: Callable[..., ArtService], *, app_config: Settings, database: Database
) -> None:
    service = make_service(
        downloads=_download_service(app_config=app_config, database=database)
    )
    with pytest.raises(InvalidRequestError):
        await service.save(
            item_id=1,
            art_type=ArtType.POSTER,
            body=SaveArtRequest(url="https://example.test/image.gif"),
            season_id=None,
        )


async def test_save_art_rejects_private_url(
    make_service: Callable[..., ArtService], *, app_config: Settings, database: Database
) -> None:
    service = make_service(
        downloads=_download_service(app_config=app_config, database=database)
    )
    with pytest.raises(InvalidRequestError) as exc_info:
        await service.save(
            item_id=1,
            art_type=ArtType.POSTER,
            body=SaveArtRequest(url="http://127.0.0.1/image.jpg"),
            season_id=None,
        )
    assert "Private" in str(exc_info.value)


async def test_save_art_refuses_at_once_to_measure_on_a_paused_host(
    make_service: Callable[..., ArtService], monkeypatch: pytest.MonkeyPatch
) -> None:
    async def accept(_target_url: str, **_kwargs: object) -> None:
        return None

    monkeypatch.setattr(choice, "_validate_art_url", accept)
    image_fetch.IMAGE_HOST_PAUSES.limited("image.tmdb.org")
    service = make_service(images=StaticImages())
    with pytest.raises(UnavailableError) as exc_info:
        await service.save(
            item_id=1,
            art_type=ArtType.POSTER,
            body=SaveArtRequest(url="https://image.tmdb.org/t/p/original/a.jpg"),
        )
    assert "image.tmdb.org is rate limiting requests" in str(exc_info.value)


@pytest.mark.parametrize(
    ("status", "error", "reason"),
    [
        (403, InvalidRequestError, r"^image\.tmdb\.org returned HTTP 403\.$"),
        (429, UnavailableError, "image.tmdb.org is rate limiting requests"),
    ],
)
async def test_save_art_says_why_a_link_cannot_be_measured(
    make_service: Callable[..., ArtService],
    status: int,
    error: type[Exception],
    reason: str,
) -> None:
    transport = httpx2.MockTransport(lambda _request: httpx2.Response(status))
    service = make_service(images=StaticImages(httpx2.AsyncClient(transport=transport)))
    with pytest.raises(error, match=reason):
        await service.save(
            item_id=1,
            art_type=ArtType.POSTER,
            body=SaveArtRequest(url="https://image.tmdb.org/t/p/original/a.jpg"),
        )


async def test_save_art_rejects_source_links_that_name_no_image(
    make_service: Callable[..., ArtService],
) -> None:
    service = make_service()
    with pytest.raises(InvalidRequestError) as exc_info:
        await service.save(
            item_id=1,
            art_type=ArtType.POSTER,
            body=SaveArtRequest(url="https://theposterdb.com/set/12345"),
            season_id=None,
        )
    assert "TPDb" in str(exc_info.value)


async def test_save_art_downloads_the_canonical_full_size_link(
    make_service: Callable[..., ArtService], monkeypatch: pytest.MonkeyPatch
) -> None:
    validated: list[str] = []

    async def stop_after_validation(target_url: str, **_kwargs: object) -> None:
        validated.append(target_url)
        raise InvalidRequestError("stop")

    monkeypatch.setattr(choice, "_validate_art_url", stop_after_validation)
    service = make_service()
    with pytest.raises(InvalidRequestError):
        await service.save(
            item_id=1,
            art_type=ArtType.POSTER,
            body=SaveArtRequest(url="https://image.tmdb.org/t/p/w342/a.jpg?api_key=x"),
            season_id=None,
        )
    assert validated == ["https://image.tmdb.org/t/p/original/a.jpg"]


async def test_save_art_returns_and_announces_the_item_as_stored(
    make_service: Callable[..., ArtService],
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def accept(_target_url: str, **_kwargs: object) -> None:
        return None

    monkeypatch.setattr(choice, "_validate_art_url", accept)
    db_session.add(make_item())
    await db_session.commit()
    publisher = RecordingPublisher()
    service = make_service(publisher=publisher)

    result = await service.save(
        item_id=1,
        art_type=ArtType.POSTER,
        body=SaveArtRequest(
            url="https://image.tmdb.org/t/p/original/a.jpg", width=1000, height=1500
        ),
    )

    assert result.selection.status == "enqueued"
    assert result.item.id == 1
    assert result.item.assets.poster.url == "https://image.tmdb.org/t/p/original/a.jpg"
    assert publisher.events == [
        (
            "library.item.upserted",
            {"item": result.item.model_dump(mode="json")},
        )
    ]


async def test_choices_for_several_slots_are_saved_together_or_not_at_all(
    make_service: Callable[..., ArtService],
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def accept(_target_url: str, **_kwargs: object) -> None:
        return None

    monkeypatch.setattr(choice, "_validate_art_url", accept)
    db_session.add(make_item())
    await db_session.commit()
    publisher = RecordingPublisher()
    service = make_service(publisher=publisher)

    def chosen(
        art_type: ArtType, name: str, season_id: int | None = None
    ) -> module.ArtChoice:
        url = f"https://image.tmdb.org/t/p/original/{name}.jpg"
        size = (3840, 2160) if art_type is ArtType.BACKGROUND else (1000, 1500)
        return module.ArtChoice(
            art_type, SaveArtRequest(url=url, width=size[0], height=size[1]), season_id
        )

    with pytest.raises(InvalidRequestError, match="season_poster"):
        await service.save_each(
            1,
            [
                chosen(ArtType.POSTER, "lost"),
                chosen(ArtType.SEASON_POSTER, "gone", season_id=404),
            ],
        )
    assert publisher.events == []

    queued, item = await service.save_each(
        1, [chosen(ArtType.POSTER, "a"), chosen(ArtType.BACKGROUND, "b")]
    )

    assert [job is not None for job in queued] == [True, True]
    assert item.assets.poster.url == "https://image.tmdb.org/t/p/original/a.jpg"
    assert item.assets.background.url == "https://image.tmdb.org/t/p/original/b.jpg"
    # The title is announced once, however many of its slots changed.
    assert [event for event, _ in publisher.events] == ["library.item.upserted"]


# --- get_art_sources guard clauses --------------------------------------------------


async def test_get_art_sources_raises_404_for_missing_item(
    make_service: Callable[..., ArtService],
) -> None:
    service = make_service(
        provider_registry=NoopProviderRegistry(), tmdb_client=unused(TMDBClient)
    )
    with pytest.raises(NotFoundError):
        await service.get_sources(
            item_id=99999,
            art_type=ArtType.POSTER,
        )


@pytest.mark.parametrize("failed_source", [None, "tmdb", "plex"])
@pytest.mark.parametrize("art_type", [ArtType.POSTER, ArtType.SEASON_POSTER])
async def test_art_sources_fetch_independently_and_keep_successful_results(
    make_service: Callable[..., ArtService],
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    failed_source: str | None,
    art_type: ArtType,
    *,
    app_config: Settings,
) -> None:
    app_config.TMDB_READ_ACCESS_TOKEN = SecretStr("test-key")
    saved_url = "https://public.test/selected.jpg"
    item = make_item(
        id=None,
        server_item_id="server-1",
        library_id="1:library-1",
        media_type=MediaType.SHOW if art_type.owned_by_season else "movie",
        tmdb_id=123,
        art={"poster": {"url": saved_url}},
    )
    db_session.add(item)
    await db_session.commit()
    season_id = None
    if art_type.owned_by_season:
        season = make_season(
            id=None,
            media_item_id=item.id,
            season_num=0,
            art={"season_poster": {"url": saved_url}},
        )
        db_session.add(season)
        await db_session.flush()
        db_session.add(
            SeasonCopy(
                season_id=season.id or 0,
                server_id=TEST_SERVER_ID,
                server_item_id="server-1",
            )
        )
        await db_session.commit()
        season_id = season.id

    tmdb_started = asyncio.Event()
    server_started = asyncio.Event()

    async def tmdb_request(
        answer: type[ImagesAnswer], path: str, params: dict[str, str]
    ) -> ImagesAnswer:
        expected_path = (
            "/tv/123/season/0/images"
            if art_type.owned_by_season
            else "/movie/123/images"
        )
        assert path == expected_path
        assert params == {"include_image_language": "en,null"}
        tmdb_started.set()
        await server_started.wait()
        if failed_source == "tmdb":
            raise httpx2.ConnectError("TMDB unavailable")
        return answer(
            posters=(
                ImageRecord.model_validate(
                    {"file_path": "/tmdb.jpg", "width": 100, "height": 150}
                ),
            )
        )

    async def server_candidates(server_id: str, requested_type: str) -> list[Any]:
        assert server_id == "server-1"
        assert requested_type == art_type
        server_started.set()
        await tmdb_started.wait()
        if failed_source == "plex":
            raise httpx2.ConnectError("Plex unavailable")
        return [ArtCandidate(url="https://public.test/plex.jpg", width=200, height=300)]

    tmdb = TMDBClient(app_config=app_config)
    monkeypatch.setattr(tmdb, "_get", tmdb_request)
    provider = SimpleNamespace(
        server_type=ServerType.PLEX, get_art_candidates=server_candidates
    )

    service = make_service(
        provider_registry=NoopProviderRegistry(provider), tmdb_client=tmdb
    )
    response = await asyncio.wait_for(
        service.get_sources(
            item_id=row_id(item),
            art_type=art_type,
            season_id=season_id,
        ),
        timeout=HANG_GUARD,
    )

    assert response.current_url == saved_url
    assert [candidate.url for candidate in response.sources["tmdb"]] == (
        []
        if failed_source == "tmdb"
        else ["https://image.tmdb.org/t/p/original/tmdb.jpg"]
    )
    assert [candidate.url for candidate in response.sources["Plex"]] == (
        [] if failed_source == "plex" else ["https://public.test/plex.jpg"]
    )


async def test_clear_season_posters_without_a_season_forgets_every_season(
    db_session: AsyncSession,
    *,
    app_config: Settings,
) -> None:
    item = make_item(
        id=None,
        media_type=MediaType.SHOW,
        server_item_id="s1",
        library_id="1:l1",
        art={"poster": {"url": "https://x/p.jpg", "file_hash": "p"}},
    )
    db_session.add(item)
    await db_session.commit()
    seasons = [
        make_season(
            id=None,
            media_item_id=item.id,
            season_num=number,
            art={"season_poster": {"url": f"https://x/{number}.jpg", "file_hash": "h"}},
        )
        for number in (1, 2)
    ]
    db_session.add_all(seasons)
    await db_session.commit()

    service = _art_service(
        app_config=app_config,
        database=database_for(one_session(db_session)),
        publisher=RecordingPublisher(),
    )
    await service.remove(row_id(item), ArtType.SEASON_POSTER, AssetRemoval())

    for season in seasons:
        await db_session.refresh(season)
        assert read_asset(season, ServerAsset.SEASON_POSTER).url is None
        assert file_hash_of(read_asset(season, ServerAsset.SEASON_POSTER)) == "h"
    await db_session.refresh(item)
    assert read_asset(item, ServerAsset.POSTER).url == "https://x/p.jpg"


def test_tmdb_and_overturedb_keep_their_images_while_servers_drop_repeats() -> None:
    def offered(*names: str) -> list[ArtCandidate]:
        return [
            ArtCandidate(url=f"https://image.tmdb.org/t/p/original/{n}.jpg")
            for n in names
        ]

    sources = in_source_order(
        {
            ArtSource.GENERATED: offered("generated"),
            ArtSource.MEDIUX: offered("mediux"),
            "Jellyfin": offered("relayed", "chosen", "jellyfin"),
            "Emby": offered("relayed", "jellyfin", "emby"),
            ArtSource.OVERTUREDB: offered("chosen"),
            ArtSource.TMDB: offered("relayed", "chosen", "tmdb"),
        }
    )

    assert {
        name: [c.url.rsplit("/", 1)[1] for c in found]
        for name, found in sources.items()
    } == {
        ArtSource.TMDB: ["relayed.jpg", "chosen.jpg", "tmdb.jpg"],
        "Jellyfin": ["jellyfin.jpg"],
        "Emby": ["emby.jpg"],
        ArtSource.MEDIUX: ["mediux.jpg"],
        ArtSource.OVERTUREDB: ["chosen.jpg"],
        ArtSource.GENERATED: ["generated.jpg"],
    }
    assert list(sources) == [
        ArtSource.TMDB,
        "Jellyfin",
        "Emby",
        ArtSource.MEDIUX,
        ArtSource.OVERTUREDB,
        ArtSource.GENERATED,
    ]


@pytest.mark.parametrize("asked", [False, True])
async def test_media_servers_left_out_by_the_settings_can_be_asked(
    db_session: AsyncSession,
    asked: bool,
    *,
    app_config: Settings,
) -> None:
    item = make_item(id=None, server_item_id="server-1", tmdb_id=None)
    db_session.add(item)
    db_session.add(AppSettings(id=SETTINGS_ROW_ID, disable_media_server_art=True))
    await db_session.commit()

    async def server_candidates(server_id: str, art_type: ArtType) -> list[Any]:
        # Unasked, the servers are never contacted.
        assert asked
        assert (server_id, art_type) == ("server-1", ArtType.POSTER)
        return [ArtCandidate(url="https://public.test/plex.jpg", width=200, height=300)]

    provider = SimpleNamespace(
        server_type=ServerType.PLEX, get_art_candidates=server_candidates
    )
    service = _art_service(
        app_config=app_config,
        database=database_for(one_session(db_session)),
        provider_registry=NoopProviderRegistry(provider),
        tmdb_client=unused(TMDBClient),
    )

    response = await service.get_sources(
        row_id(item), ArtType.POSTER, media_servers=asked
    )

    assert response.media_servers_left_out is not asked
    assert [c.url for c in response.sources.get("Plex", [])] == (
        ["https://public.test/plex.jpg"] if asked else []
    )


async def test_season_art_needs_a_season_of_the_item(
    make_service: Callable[..., ArtService],
    db_session: AsyncSession,
    database: Database,
) -> None:
    db_session.add(make_item(id=1, media_type=MediaType.SHOW))
    for number in (1, 2):
        db_session.add(
            make_season(
                id=number,
                season_num=number,
                art={"season_poster": {"url": "https://images.test/season.jpg"}},
            )
        )
    await db_session.commit()
    service = make_service()

    await service.remove(1, ArtType.SEASON_POSTER, AssetRemoval(), season_id=2)
    with pytest.raises(InvalidRequestError, match="naming a season of this item"):
        await service.remove(1, ArtType.SEASON_POSTER, AssetRemoval(), season_id=9)

    async with database.read_session() as session:
        chosen = [
            read_asset(await session.get_one(Season, number), ServerAsset.SEASON_POSTER)
            for number in (1, 2)
        ]
        assert [asset.url is None for asset in chosen] == [False, True]


async def test_a_media_servers_image_is_only_taken_into_a_folder(
    make_service: Callable[..., ArtService],
    db_session: AsyncSession,
) -> None:
    service = make_service(downloads=idle_downloads())
    shown = ArtSelection(source="http://127.0.0.1:32400/thumb/1", stored_url=None)
    filed, bare = make_item(id=1), make_item(id=2, folder_path=None)
    db_session.add_all([filed, bare])
    await db_session.flush()

    assert await service.record_selection(
        db_session, filed, filed, ArtType.POSTER, shown
    )
    with pytest.raises(InvalidRequestError, match="needs an item with a local folder"):
        await service.record_selection(db_session, bare, bare, ArtType.POSTER, shown)


async def test_a_choice_for_a_title_its_servers_dropped_is_not_shown(
    make_service: Callable[..., ArtService],
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db_session.add(make_item(id=1, server_removed_at=utc_now()))
    await db_session.commit()
    service = make_service(downloads=idle_downloads())

    async def select(*_args: object) -> ArtSelection:
        return ArtSelection(source="http://127.0.0.1:32400/thumb/1", stored_url=None)

    monkeypatch.setattr(ArtSelector, "select", select)

    with pytest.raises(NotFoundError, match="Item not found"):
        await service.save(
            1,
            ArtType.POSTER,
            SaveArtRequest(
                url="http://127.0.0.1:32400/thumb/1", width=1000, height=1500
            ),
        )
