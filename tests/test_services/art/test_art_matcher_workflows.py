"""Art matcher filtering, caching, and ordering tests."""

lazy import asyncio
lazy from pathlib import Path

lazy import pytest

lazy from overture.config import Settings
lazy from overture.db.session import Database
lazy from overture.domain import ArtLanguageFilter, ArtType, AspectRatioTolerance
lazy from overture.integrations.proxy import ProxyClientManager
lazy from overture.runtime import build_runtime
lazy from overture.schemas.art import ArtCandidate
lazy from overture.services.art import matcher as matcher_module
lazy from overture.services.art.candidates import ArtCandidates, CandidatePolicy
lazy from overture.services.art.matcher import ArtMatcher, ArtMatcherCache
lazy from overture.services.image_workers import ImageWorkers
lazy from overture.services.storage.assets import AssetStorage
lazy from overture.utils.image_fetch import (
    FetchedImage,
    ImageNotFoundError,
    RemoteImageError,
)
lazy from tests.helpers.runtime_helpers import (
    NoopProviderRegistry,
    make_local_assets,
    unused,
)
lazy from tests.helpers.waits import HANG_GUARD


def _policy(tolerance: AspectRatioTolerance) -> CandidatePolicy:
    return CandidatePolicy(
        art_language_filter=ArtLanguageFilter.ALL,
        aspect_ratio_tolerance=tolerance,
        disable_media_server_art=False,
        skip_media_server_tmdb_urls=False,
        mediux_art=True,
    )


def test_source_candidates_follow_selected_aspect_ratio_tolerance() -> None:
    strict = _policy(AspectRatioTolerance.STRICT)
    off = _policy(AspectRatioTolerance.OFF)
    url = "https://image.test/a.jpg"

    assert strict.accepts(
        ArtCandidate(url=url, width=1000, height=1500), ArtType.POSTER
    )
    assert not strict.accepts(
        ArtCandidate(url=url, width=1000, height=1000), ArtType.POSTER
    )
    assert not strict.accepts(ArtCandidate(url=url), ArtType.POSTER)
    assert off.accepts(ArtCandidate(url=url), ArtType.POSTER)
    assert strict.accepts(
        ArtCandidate(url=url, width=1920, height=1080), ArtType.BACKGROUND
    )


async def test_match_candidates_skips_images_narrower_than_the_reference(
    monkeypatch: pytest.MonkeyPatch,
    *,
    app_config: Settings,
    database: Database,
    image_clients: ProxyClientManager,
) -> None:
    async def fake_cached_url_phash(url: str, **_kwargs: object) -> str | None:
        return {
            "https://ok.test/tmdb.jpg": "near",
            "https://ok.test/plex.jpg": "same",
            "https://ok.test/original.jpg": "same",
        }.get(url)

    def fake_distance(_reference: str, candidate: str) -> int:
        return {"near": 3, "same": 0}[candidate]

    image_workers = ImageWorkers(app_config.IMAGE_WORKERS)
    cache = ArtMatcherCache(
        image_workers=image_workers,
        provider_registry=NoopProviderRegistry(),
        image_clients=image_clients,
        app_config=app_config,
    )
    monkeypatch.setattr(cache, "cached_url_phash", fake_cached_url_phash)
    monkeypatch.setattr(matcher_module, "hamming_distance", fake_distance)

    comparison = await ArtMatcher(
        image_workers=image_workers,
        local_assets=make_local_assets(
            app_config=app_config,
            database=database,
            asset_storage=AssetStorage(app_config=app_config),
        ),
        provider_registry=NoopProviderRegistry(),
        candidates=unused(ArtCandidates),
        image_clients=image_clients,
        cache=cache,
        app_config=app_config,
        database=database,
        compare_concurrency=2,
    ).match_candidates(
        "reference",
        [
            ArtCandidate(
                url="https://bad.test/small.jpg",
                width=100,
                height=150,
                source="tmdb",
            ),
            ArtCandidate(
                url="https://bad.test/wide.jpg",
                width=1000,
                height=1000,
                source="tmdb",
            ),
            ArtCandidate(
                url="https://bad.test/unknown.jpg",
                source="tmdb",
            ),
            ArtCandidate(
                url="https://unreadable.test/image.jpg",
                width=1000,
                height=1500,
            ),
            ArtCandidate(
                url="https://ok.test/tmdb.jpg",
                width=1000,
                height=1500,
                source="tmdb",
            ),
            ArtCandidate(
                url="https://ok.test/plex.jpg",
                width=900,
                height=1350,
                source="plex",
            ),
            ArtCandidate(
                url="https://ok.test/original.jpg",
                preview_url="https://unreadable.test/preview.avif",
                width=1000,
                height=1500,
                source="mediux",
            ),
        ],
        threshold=5,
        reference_width=500,
    )

    # The shape of an image is the candidate policy's concern, not the
    # matcher's: only the narrow one is skipped, and three cannot be read.
    assert comparison.prefiltered == 1
    # An image whose preview cannot be read is compared as the original.
    assert comparison.compared == 3
    assert comparison.failed == 3
    assert [match.url for match in comparison.matches] == [
        "https://ok.test/original.jpg",
        "https://ok.test/plex.jpg",
        "https://ok.test/tmdb.jpg",
    ]
    assert [match.hamming for match in comparison.matches] == [0, 0, 3]


async def test_cached_url_phash_caches_success(
    monkeypatch: pytest.MonkeyPatch,
    *,
    app_config: Settings,
    image_clients: ProxyClientManager,
) -> None:
    calls = 0
    image_workers = ImageWorkers(app_config.IMAGE_WORKERS)
    cache = ArtMatcherCache(
        image_workers=image_workers,
        provider_registry=NoopProviderRegistry(),
        image_clients=image_clients,
        app_config=app_config,
    )

    async def fake_fetch_match_image(*_args: object, **_kwargs: object) -> FetchedImage:
        nonlocal calls
        calls += 1
        return FetchedImage(b"image", "image/jpeg")

    async def fake_compute(_data: bytes) -> str:
        return "abc123"

    monkeypatch.setattr(cache, "fetch", fake_fetch_match_image)
    monkeypatch.setattr(image_workers, "compute_from_bytes", fake_compute)

    first = await cache.cached_url_phash("https://images.test/poster.jpg")
    second = await cache.cached_url_phash("https://images.test/poster.jpg")

    assert first == "abc123"
    assert second == "abc123"
    assert calls == 1
    assert (
        await cache.cached_url_phash("https://images.test/poster.jpg", fresh=True)
        == "abc123"
    )
    assert calls == 2


async def test_cached_url_phash_returns_none_when_fetch_fails(
    monkeypatch: pytest.MonkeyPatch,
    *,
    app_config: Settings,
    image_clients: ProxyClientManager,
) -> None:
    cache = ArtMatcherCache(
        image_workers=ImageWorkers(app_config.IMAGE_WORKERS),
        provider_registry=NoopProviderRegistry(),
        image_clients=image_clients,
        app_config=app_config,
    )

    async def fake_fetch_match_image(*_args: object, **_kwargs: object) -> FetchedImage:
        raise ImageNotFoundError("not found")

    monkeypatch.setattr(cache, "fetch", fake_fetch_match_image)

    assert await cache.cached_url_phash("https://images.test/missing.jpg") is None


async def test_cached_url_phash_keeps_waiters_serialized_after_a_failure(
    monkeypatch: pytest.MonkeyPatch,
    *,
    app_config: Settings,
    image_clients: ProxyClientManager,
) -> None:
    first_started = asyncio.Event()
    release_first = asyncio.Event()
    second_started = asyncio.Event()
    release_second = asyncio.Event()
    calls = 0
    running = 0
    peak = 0
    image_workers = ImageWorkers(app_config.IMAGE_WORKERS)
    cache = ArtMatcherCache(
        image_workers=image_workers,
        provider_registry=NoopProviderRegistry(),
        image_clients=image_clients,
        app_config=app_config,
    )

    async def fake_fetch_match_image(*_args: object, **_kwargs: object) -> FetchedImage:
        nonlocal calls, running, peak
        calls += 1
        running += 1
        peak = max(peak, running)
        try:
            if calls == 1:
                first_started.set()
                await release_first.wait()
                raise RemoteImageError("temporary")
            second_started.set()
            await release_second.wait()
            return FetchedImage(b"image", "image/jpeg")
        finally:
            running -= 1

    async def fake_compute(_data: bytes) -> str:
        return "abc123"

    monkeypatch.setattr(cache, "fetch", fake_fetch_match_image)
    monkeypatch.setattr(image_workers, "compute_from_bytes", fake_compute)

    first = asyncio.create_task(
        cache.cached_url_phash("https://images.test/poster.jpg")
    )
    await first_started.wait()
    second = asyncio.create_task(
        cache.cached_url_phash("https://images.test/poster.jpg")
    )
    release_first.set()
    assert await asyncio.gather(first, second) == [None, None]
    assert calls == 1

    retry = asyncio.create_task(
        cache.cached_url_phash("https://images.test/poster.jpg")
    )
    await second_started.wait()
    third = asyncio.create_task(
        cache.cached_url_phash("https://images.test/poster.jpg")
    )
    await asyncio.sleep(0)
    assert calls == 2
    release_second.set()
    assert await asyncio.gather(retry, third) == ["abc123", "abc123"]

    assert peak == 1


async def test_one_hash_worker_compares_two_candidates_at_once(
    monkeypatch: pytest.MonkeyPatch,
    app_config: Settings,
    database: Database,
    tmp_path: Path,
) -> None:
    runtime = build_runtime(
        app_settings=app_config.model_copy(update={"IMAGE_WORKERS": 1}),
        database=database,
        config_dir=tmp_path,
    )
    running = 0
    peak = 0
    two_running = asyncio.Event()
    release = asyncio.Event()

    class SlowCache:
        async def cached_url_phash(self, _url: str) -> str | None:
            nonlocal running, peak
            running += 1
            peak = max(peak, running)
            if running == 2:
                two_running.set()
            await release.wait()
            running -= 1
            return None

    monkeypatch.setattr(runtime.art_matcher, "_cache", SlowCache())
    comparison = asyncio.create_task(
        runtime.art_matcher.match_candidates(
            "reference",
            [ArtCandidate(url=f"https://ok.test/{n}.jpg") for n in range(5)],
        )
    )
    await asyncio.wait_for(two_running.wait(), timeout=HANG_GUARD)
    for _ in range(10):
        await asyncio.sleep(0)
    assert peak == 2
    release.set()
    assert (await comparison).failed == 5
