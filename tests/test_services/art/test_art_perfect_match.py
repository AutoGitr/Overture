"""Coverage for byte-for-byte comparison of remote artwork with the local file."""

lazy from typing import Any, override

lazy import httpx2
lazy import pytest

lazy from overture.config import MediaServerConfig, Settings
lazy from overture.schemas.art import ArtCandidate
lazy from overture.services.art import matcher_cache
lazy from overture.services.art import perfect_match as module
lazy from overture.services.art.matcher_cache import ArtMatcherCache
lazy from overture.services.image_workers import ImageWorkers
lazy from overture.utils.hashing import compute_bytes_hash
lazy from overture.utils.image_fetch import FetchedImage
lazy from tests.helpers.factories import png_header
lazy from tests.helpers.media_servers import attached_registry, configure, server_of
lazy from tests.helpers.runtime_helpers import (
    NoopProviderRegistry,
    StaticImageClients,
    unused,
)

LOCAL_BYTES = b"identical-bytes"


#: The hash of the bytes Overture holds.
LOCAL_HASH = compute_bytes_hash(LOCAL_BYTES)


class FakeCache(ArtMatcherCache):
    """Serves one remote image, or one failure, and records what was fetched."""

    def __init__(self, remote: bytes | Exception) -> None:
        self._remote = remote
        self.fetched: list[str] = []

    @override
    async def fetch(self, url: str) -> FetchedImage:
        self.fetched.append(url)
        if isinstance(self._remote, Exception):
            raise self._remote
        return FetchedImage(data=self._remote, media_type="image/jpeg")


@pytest.mark.parametrize("hamming", [0, 1])
@pytest.mark.parametrize("remote", [LOCAL_BYTES, b"different-bytes"])
async def test_close_matches_are_compared_with_the_original_bytes(
    hamming: int, remote: bytes
) -> None:
    cache = FakeCache(remote)
    matches: list[ArtCandidate] = [
        ArtCandidate(
            hamming=hamming,
            url="https://example.test/a.jpg",
            preview_url="https://example.test/preview.jpg",
            source="tmdb",
        )
    ]

    errors = await module.annotate_perfect_matches(LOCAL_HASH, matches, cache=cache)

    assert errors == []
    assert bool(matches[0].perfect_match) == (remote == LOCAL_BYTES)
    assert cache.fetched == ["https://example.test/a.jpg"]


async def test_distant_and_urlless_matches_are_never_fetched() -> None:
    cache = FakeCache(LOCAL_BYTES)
    matches: list[ArtCandidate] = [
        ArtCandidate(hamming=2, url="https://example.test/far.jpg"),
        ArtCandidate(hamming=0, url=""),
    ]

    await module.annotate_perfect_matches(LOCAL_HASH, matches, cache=cache)

    assert cache.fetched == []
    assert all(match.perfect_match is None for match in matches)


async def test_different_bytes_are_not_identical() -> None:
    assert not await module.remote_matches_file(
        "https://example.test/a.jpg",
        LOCAL_HASH,
        cache=FakeCache(LOCAL_BYTES + b"!"),
    )


async def test_fetch_failure_is_reported_not_annotated() -> None:
    matches: list[ArtCandidate] = [
        ArtCandidate(hamming=0, url="https://example.test/a.jpg")
    ]

    errors = await module.annotate_perfect_matches(
        LOCAL_HASH, matches, cache=FakeCache(httpx2.ConnectError("offline"))
    )

    assert matches[0].perfect_match is None
    assert len(errors) == 1
    assert errors[0].startswith("perfect-match verification failed: ")


class _HeaderProvider:
    def __init__(self, server: MediaServerConfig) -> None:
        self.server = server

    def get_download_headers(self, url: str) -> dict[str, str]:
        return {"X-Token": "server"} if url.startswith("http://media.test") else {}


@pytest.mark.parametrize(
    ("url", "trusted", "headers"),
    [
        ("http://media.test:32400/thumb", True, {"X-Token": "server"}),
        ("https://example.test/a.jpg", False, {}),
    ],
)
async def test_only_the_media_server_is_fetched_as_trusted_with_its_headers(
    monkeypatch: pytest.MonkeyPatch,
    url: str,
    trusted: bool,
    headers: dict[str, str],
    *,
    app_config: Settings,
) -> None:
    configure(app_config, url="http://media.test:32400")
    calls: list[dict[str, Any]] = []

    async def fetch_image(_url: str, _client: object, **kwargs: Any) -> FetchedImage:
        calls.append(kwargs)
        return FetchedImage(data=LOCAL_BYTES, media_type="image/jpeg")

    monkeypatch.setattr(matcher_cache, "fetch_image", fetch_image)

    cache = ArtMatcherCache(
        image_workers=unused(ImageWorkers),
        provider_registry=NoopProviderRegistry(_HeaderProvider(server_of(app_config))),
        image_clients=StaticImageClients(),
        app_config=app_config,
    )
    await cache.fetch(url)

    assert calls == [
        {
            "allow_generic_image": True,
            "allow_private": trusted,
            "headers": headers,
        }
    ]


@pytest.mark.parametrize(
    ("threshold", "compared_within"),
    [(-1, module.PERFECT_MATCH_MAX_DISTANCE), (0, 1), (1, 1), (5, 5)],
)
def test_runs_compare_as_far_as_a_perfect_match_can_sit(
    threshold: int, compared_within: int
) -> None:
    assert module.comparison_threshold(threshold) == compared_within


@pytest.mark.parametrize(
    ("threshold", "accepted"),
    [(-1, ["perfect"]), (0, ["perfect", "exact"]), (3, ["perfect", "exact", "near"])],
)
def test_runs_accept_perfect_matches_at_any_threshold(
    threshold: int, accepted: list[str]
) -> None:
    matches = [
        ArtCandidate(url="perfect", hamming=1, perfect_match=True),
        ArtCandidate(url="exact", hamming=0),
        ArtCandidate(url="near", hamming=3),
    ]

    assert [match.url for match in module.accepted_matches(matches, threshold)] == (
        accepted
    )


async def test_the_cache_downloads_a_link_through_the_shared_clients(
    app_config: Settings,
) -> None:
    image_bytes = png_header(20, 30)
    clients = StaticImageClients(
        httpx2.AsyncClient(
            transport=httpx2.MockTransport(
                lambda _request: httpx2.Response(
                    200, content=image_bytes, headers={"content-type": "image/png"}
                )
            )
        )
    )
    cache = ArtMatcherCache(
        image_workers=ImageWorkers(1),
        provider_registry=attached_registry(app_config),
        image_clients=clients,
        app_config=app_config,
    )

    image = await cache.fetch("https://images.test/poster.jpg")

    assert image.data == image_bytes
    assert clients.requested_urls == ["https://images.test/poster.jpg"]
