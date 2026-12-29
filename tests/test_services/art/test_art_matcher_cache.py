"""Art matcher filtering, caching, and ordering tests."""

lazy import asyncio
lazy from concurrent.futures import ThreadPoolExecutor
lazy from io import BytesIO
lazy from pathlib import Path

lazy import httpx2
lazy import pytest
lazy from PIL import Image

lazy from overture.config import Settings
lazy from overture.db.session import Database
lazy from overture.domain import ArtLanguageFilter, ArtType, AspectRatioTolerance
lazy from overture.runtime import RuntimeServices
lazy from overture.schemas.art import ArtCandidate
lazy from overture.services.art.candidates import (
    CandidatePolicy,
    CandidateSources,
)
lazy from overture.services.art.match import ArtReference
lazy from overture.services.art.matcher import ArtMatcherCache
lazy from overture.services.image_workers import ImageWorkers
lazy from overture.services.servers.images import RemoteImages
lazy from overture.utils.image_fetch import (
    FetchedImage,
    ImageNotFoundError,
    RemoteImageError,
)
lazy from overture.utils.waiting import waited_on
lazy from tests.helpers.runtime_helpers import (
    StaticImages,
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


async def test_cached_url_phash_caches_success(
    monkeypatch: pytest.MonkeyPatch,
    *,
    app_config: Settings,
    images: RemoteImages,
) -> None:
    calls = 0
    image_workers = ImageWorkers(app_config.IMAGE_WORKERS)
    cache = ArtMatcherCache(
        image_workers=image_workers,
        images=images,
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
    images: RemoteImages,
) -> None:
    cache = ArtMatcherCache(
        image_workers=ImageWorkers(app_config.IMAGE_WORKERS),
        images=images,
    )

    async def fake_fetch_match_image(*_args: object, **_kwargs: object) -> FetchedImage:
        raise ImageNotFoundError("not found")

    monkeypatch.setattr(cache, "fetch", fake_fetch_match_image)

    assert await cache.cached_url_phash("https://images.test/missing.jpg") is None


@pytest.mark.usefixtures("pause_clock")
async def test_a_run_waits_out_a_rate_limit_and_a_person_does_not() -> None:
    buffer = BytesIO()
    Image.new("RGB", (2, 3)).save(buffer, format="PNG")
    limits = iter(httpx2.Response(429) for _ in range(2))
    hosts = httpx2.MockTransport(
        lambda _request: (
            next(limits, None) or httpx2.Response(200, content=buffer.getvalue())
        )
    )
    cache = ArtMatcherCache(
        image_workers=ImageWorkers(1, executor=ThreadPoolExecutor(1)),
        images=StaticImages(httpx2.AsyncClient(transport=hosts)),
    )

    with waited_on():
        assert await cache.cached_url_phash("https://images.test/a.png") is None
    assert await cache.cached_url_phash("https://images.test/a.png") is not None


async def test_cached_url_phash_keeps_waiters_serialized_after_a_failure(
    monkeypatch: pytest.MonkeyPatch,
    *,
    app_config: Settings,
    images: RemoteImages,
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
        images=images,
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
    runtime = RuntimeServices(
        app_config.model_copy(update={"IMAGE_WORKERS": 1}),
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
        runtime.art_matcher.match(
            ArtReference("the local file", "reference"),
            CandidateSources(
                {"": [ArtCandidate(url=f"https://ok.test/{n}.jpg") for n in range(5)]}
            ),
            5,
        )
    )
    await asyncio.wait_for(two_running.wait(), timeout=HANG_GUARD)
    for _ in range(10):
        await asyncio.sleep(0)
    assert peak == 2
    release.set()
    assert (await comparison).errors == ["could not compare 5 candidates"]
