"""Matching artwork candidates with the image in place."""

lazy from pathlib import Path
lazy from typing import Any, override

lazy import pytest
lazy from sqlalchemy.ext.asyncio import async_sessionmaker
lazy from sqlmodel.ext.asyncio.session import AsyncSession

lazy from overture.config import Settings
lazy from overture.db.ledger import read_asset
lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.models.season import Season
lazy from overture.db.models.settings import AppSettings
lazy from overture.db.session import Database
lazy from overture.domain import ArtType, AspectRatioTolerance, MediaType, ServerAsset
lazy from overture.media_servers.errors import MediaServerError
lazy from overture.schemas.art import ArtCandidate
lazy from overture.services.art.candidates import (
    ArtCandidates,
    CandidatePolicy,
    CandidateSources,
)
lazy from overture.services.art.match import (
    PERFECT_MATCH_MAX_DISTANCE,
    ArtMatch,
    ArtReference,
    accepted_matches,
    comparison_threshold,
)
lazy from overture.services.art.matcher import ArtMatcher, ImageComparison
lazy from overture.services.art.matcher_cache import ArtMatcherCache
lazy from overture.services.image_workers import ImageWorkers
lazy from overture.services.servers.images import RemoteImages
lazy from overture.services.storage.assets import AssetStorage
lazy from overture.utils.errors import ConflictError, NotFoundError, UpstreamError
lazy from overture.utils.hashing import compute_bytes_hash
lazy from overture.utils.image_fetch import FetchedImage, RemoteImageError
lazy from overture.utils.phash import PHASH_HEX_LENGTH
lazy from tests.helpers.factories import file_hash_of, file_of, jpeg, seed_asset
lazy from tests.helpers.media_servers import served_item
lazy from tests.helpers.runtime_helpers import (
    NoopProviderRegistry,
    make_local_assets,
    unused,
)

HOST = "https://images.test/"
HELD = b"the bytes in place"


def fingerprint(distance: int) -> str:
    """Return a fingerprint *distance* steps of 8 bits from the art in place's."""
    return f"{(1 << distance * 8) - 1:0{PHASH_HEX_LENGTH}x}"


IN_PLACE = ArtReference(
    "the local file", fingerprint(0), compute_bytes_hash(HELD), width=500
)


class Images(ArtMatcherCache):
    """The images behind links: how far each is, and its original bytes."""

    def __init__(
        self,
        fingerprints: dict[str, str] | None = None,
        originals: dict[str, bytes] | None = None,
    ) -> None:
        self.fingerprints = fingerprints or {}
        self.originals = originals or {}
        self.fingerprinted: list[tuple[str, bool]] = []
        self.fetched: list[str] = []

    @override
    async def cached_url_phash(self, url: str, *, fresh: bool = False) -> str | None:
        name = url.removeprefix(HOST)
        self.fingerprinted.append((name, fresh))
        return self.fingerprints.get(name)

    @override
    async def fetch(self, url: str) -> FetchedImage:
        name = url.removeprefix(HOST)
        self.fetched.append(name)
        if name not in self.originals:
            raise RemoteImageError("HTTP 404")
        return FetchedImage(self.originals[name], "image/jpeg")


class Server:
    """A media server showing *shown*, or failing."""

    def __init__(self, shown: str | Exception | None) -> None:
        self.shown = shown

    async def current_image_url(self, item_id: str, art_type: ArtType) -> str | None:
        assert (item_id, art_type) == ("srv-1", ArtType.POSTER)
        if isinstance(self.shown, Exception):
            raise self.shown
        return self.shown


class Candidates(ArtCandidates):
    """Offers one image and records what it was asked."""

    def __init__(self, *names: str) -> None:
        self.names = names
        self.asked: list[dict[str, Any]] = []

    @override
    async def gather(
        self, item: MediaItem, art_type: ArtType, **asked: Any
    ) -> CandidateSources:
        self.asked.append(asked)
        return offering(*(candidate(name) for name in self.names))


def candidate(name: str, width: int | None = None, **fields: Any) -> ArtCandidate:
    return ArtCandidate(
        url=HOST + name, width=width, height=width and width * 3 // 2, **fields
    )


def offering(*candidates: ArtCandidate) -> CandidateSources:
    return CandidateSources({"tmdb": list(candidates)})


def names(match: ArtMatch) -> list[str]:
    return [found.url.removeprefix(HOST) for found in match.matches]


@pytest.fixture
def build_matcher(app_config: Settings, database: Database) -> Any:
    def build(
        images: Images,
        *,
        candidates: ArtCandidates | None = None,
        server: Server | None = None,
    ) -> ArtMatcher:
        return ArtMatcher(
            image_workers=ImageWorkers(app_config.IMAGE_WORKERS),
            local_assets=make_local_assets(
                app_config=app_config,
                database=database,
                asset_storage=AssetStorage(app_config=app_config),
            ),
            provider_registry=NoopProviderRegistry(server or Server(None)),
            candidates=candidates or unused(ArtCandidates),
            images=unused(RemoteImages),
            cache=images,
            database=database,
            compare_concurrency=2,
        )

    return build


async def test_the_nearest_and_largest_candidates_come_first(
    build_matcher: Any,
) -> None:
    images = Images(
        {
            "tmdb": fingerprint(3),
            "small": fingerprint(2),
            "large": fingerprint(2),
            # Its preview is missing, so the original is compared.
            "original": fingerprint(0),
            "far": fingerprint(6),
            # A fingerprint of another length cannot be compared.
            "broken": "0",
        }
    )

    found = await build_matcher(images).match(
        ArtReference("the uploaded image", fingerprint(0), width=500),
        offering(
            candidate("narrow", 499),
            candidate("tmdb", 1000),
            candidate("small", 600),
            candidate("large", 2000),
            candidate("original", preview_url=HOST + "preview"),
            candidate("far", 1000),
            candidate("broken"),
            candidate("unreadable"),
        ),
        5,
    )

    assert names(found) == ["original", "large", "small", "tmdb"]
    assert [match.hamming for match in found.matches] == [0, 2, 2, 3]
    assert (found.compared, found.rejected) == (5, 1)
    assert found.errors == ["could not compare 2 candidates"]
    assert "narrow" not in dict(images.fingerprinted)
    # Without the bytes in place there is nothing to compare originals with.
    assert images.fetched == []


@pytest.mark.parametrize("size", [100, 1000])
async def test_tmdb_comes_first_among_equal_matches(
    build_matcher: Any, size: int
) -> None:
    equal = {"plex": fingerprint(1), "tmdb": fingerprint(1)}

    found = await build_matcher(Images(equal)).match(
        ArtReference("the uploaded image", fingerprint(0)),
        offering(
            candidate("plex", size, source="Plex"),
            candidate("tmdb", size, source="tmdb"),
        ),
        5,
    )

    assert names(found) == ["tmdb", "plex"]


async def test_close_candidates_are_compared_byte_for_byte(build_matcher: Any) -> None:
    images = Images(
        {
            "same picture": fingerprint(0),
            "same file": fingerprint(PERFECT_MATCH_MAX_DISTANCE),
            "gone": fingerprint(1),
            "similar": fingerprint(PERFECT_MATCH_MAX_DISTANCE + 1),
        },
        {"same picture": b"recompressed", "same file": HELD, "similar": HELD},
    )

    found = await build_matcher(images).match(
        IN_PLACE, offering(*(candidate(name) for name in images.fingerprints)), 5
    )

    assert names(found) == ["same file", "same picture", "gone", "similar"]
    assert [match.perfect_match for match in found.matches] == [True, *[False] * 3]
    assert sorted(images.fetched) == ["gone", "same file", "same picture"]
    assert found.errors == ["perfect-match verification failed: HTTP 404"]


async def test_sources_that_failed_leave_the_comparison_incomplete(
    build_matcher: Any,
) -> None:
    sources = CandidateSources(errors=["TMDB artwork lookup failed: HTTP 500"])

    found = await build_matcher(Images()).match(IN_PLACE, sources, 5)

    assert found.response(5).status == "Error - TMDB artwork lookup failed: HTTP 500"


_MATCHED = [
    candidate("a", hamming=0, perfect_match=True),
    candidate("b", hamming=2),
]


@pytest.mark.parametrize(
    ("match", "threshold", "status"),
    [
        (
            ArtMatch(IN_PLACE, _MATCHED, compared=4),
            5,
            "Matched 2 of 4 compared with the local file, 1 identical to it",
        ),
        (
            ArtMatch(
                IN_PLACE, _MATCHED[1:], compared=4, rejected=3, errors=["one", "two"]
            ),
            5,
            (
                "Matched 1 of 4 compared with the local file, "
                "3 rejected on size or aspect ratio; incomplete comparison: one; two"
            ),
        ),
        (
            ArtMatch(IN_PLACE, compared=4, errors=["one", "two"]),
            5,
            "Error - one; two",
        ),
        (
            ArtMatch(None),
            5,
            (
                "No match - no local file, media-server image or saved URL to compare "
                "against"
            ),
        ),
        (
            ArtMatch(IN_PLACE),
            5,
            "No match - no candidates returned by enabled artwork providers",
        ),
        (
            ArtMatch(IN_PLACE, rejected=1),
            5,
            "No match - 1 candidate rejected on size or aspect ratio",
        ),
        (
            ArtMatch(IN_PLACE, compared=4, rejected=3),
            5,
            (
                "No match - nothing within distance 5 of the local file, "
                "3 rejected on size or aspect ratio"
            ),
        ),
        (
            ArtMatch(IN_PLACE, compared=4),
            -1,
            "No match - no perfect match for the local file",
        ),
    ],
)
def test_the_status_says_what_was_found_or_why_nothing_was(
    match: ArtMatch, threshold: int, status: str
) -> None:
    response = match.response(threshold)

    assert response.status == status
    assert response.matches == match.matches


@pytest.mark.parametrize(
    ("threshold", "compared_within", "accepted"),
    [(-1, 1, ["a"]), (0, 1, ["a", "c"]), (3, 3, ["a", "c", "b"])],
)
def test_runs_take_identical_images_at_any_threshold(
    threshold: int, compared_within: int, accepted: list[str]
) -> None:
    offered = [_MATCHED[0], candidate("c", hamming=0), _MATCHED[1]]
    found = ArtMatch(IN_PLACE, accepted_matches(offered, threshold))

    assert comparison_threshold(threshold) == compared_within
    assert names(found) == accepted


async def test_a_title_is_matched_by_its_file_as_it_is_now(
    tmp_path: Path, db_session: AsyncSession, build_matcher: Any
) -> None:
    local = jpeg("red", (40, 60))
    (tmp_path / "poster.jpg").write_bytes(local)
    item = MediaItem(
        id=1, title="Changed", media_type=MediaType.MOVIE, folder_path=str(tmp_path)
    )
    # A stale record of an earlier file: the match must not trust it.
    seed_asset(
        item,
        ArtType.POSTER,
        file_hash=compute_bytes_hash(b"old-image"),
        fingerprint=fingerprint(9),
        file_mtime_ns=1,
        file_size=9,
    )
    db_session.add_all(
        [item, AppSettings(id=1, aspect_ratio_tolerance=AspectRatioTolerance.LENIENT)]
    )
    await db_session.commit()
    candidates = Candidates("poster", "narrow")
    images = Images()
    matcher = build_matcher(images, candidates=candidates)

    found = await matcher.match_item_art(1, ArtType.POSTER, include_overturedb=True)

    await db_session.refresh(item)
    slot = read_asset(item, ServerAsset.POSTER)
    file = file_of(slot)
    assert file_hash_of(slot) == compute_bytes_hash(local)
    assert found.reference == ArtReference(
        "the local file", file.fingerprint or "", compute_bytes_hash(local), 40
    )
    [asked] = candidates.asked
    assert asked["policy"] == CandidatePolicy.of(
        AppSettings(aspect_ratio_tolerance=AspectRatioTolerance.LENIENT)
    )
    assert asked["include_overturedb"] is True
    assert asked["season_num"] is None


@pytest.mark.parametrize(
    ("shown", "saved", "compared", "name"),
    [
        ("shown", "saved", "shown", "the media server's image"),
        (None, "saved", "saved", "the saved URL's image"),
    ],
)
async def test_without_a_file_the_servers_image_then_the_saved_one_is_compared(
    database: Database,
    build_matcher: Any,
    shown: str | None,
    saved: str,
    compared: str,
    name: str,
) -> None:
    await _remote_item(database, HOST + saved)
    images = Images({compared: fingerprint(1), "poster": fingerprint(3)})
    matcher = build_matcher(
        images, candidates=Candidates("poster"), server=Server(shown and HOST + shown)
    )

    found = await matcher.match_item_art(1, ArtType.POSTER, include_overturedb=False)

    assert found.reference == ArtReference(name, fingerprint(1))
    assert names(found) == ["poster"]
    assert found.matches[0].hamming == 2
    # The server's image may have changed behind its link.
    assert images.fingerprinted == [(compared, True), ("poster", False)]


async def test_without_any_reference_nothing_is_compared(
    db_session: AsyncSession, build_matcher: Any
) -> None:
    db_session.add(MediaItem(id=1, title="Bare", media_type=MediaType.MOVIE))
    await db_session.commit()

    assert await build_matcher(Images()).match_item_art(
        1, ArtType.POSTER, include_overturedb=False
    ) == ArtMatch(None)


async def test_a_server_that_fails_is_no_evidence_it_has_no_image(
    database: Database, build_matcher: Any
) -> None:
    await _remote_item(database, HOST + "saved")
    server = Server(MediaServerError("Plex is not answering"))

    with pytest.raises(UpstreamError, match="read media-server artwork selection"):
        await build_matcher(Images(), server=server).match_item_art(
            1, ArtType.POSTER, include_overturedb=False
        )


async def test_a_reference_that_cannot_be_read_is_an_error(
    db_session: AsyncSession, build_matcher: Any
) -> None:
    local = MediaItem(id=1, title="L", media_type=MediaType.MOVIE, folder_path="/gone")
    saved = MediaItem(id=2, title="S", media_type=MediaType.MOVIE)
    seed_asset(local, ArtType.POSTER, file_hash="held")
    seed_asset(saved, ArtType.POSTER, url=HOST + "saved.jpg")
    db_session.add_all([local, saved])
    await db_session.commit()
    matcher = build_matcher(Images())

    with pytest.raises(ConflictError, match="the local file could not be decoded"):
        await matcher.match_item_art(
            1, ArtType.POSTER, include_overturedb=False, refresh=False
        )
    with pytest.raises(UpstreamError, match="Could not read remote artwork reference"):
        await matcher.match_item_art(2, ArtType.POSTER, include_overturedb=False)


@pytest.mark.parametrize(
    ("item_id", "art_type", "season_id"),
    [
        (404, ArtType.POSTER, None),
        (1, ArtType.SEASON_POSTER, 404),
        # A season of another show.
        (1, ArtType.SEASON_POSTER, 10),
    ],
)
async def test_a_title_or_season_that_is_gone_cannot_be_matched(
    isolated_session_factory: async_sessionmaker[AsyncSession],
    build_matcher: Any,
    item_id: int,
    art_type: ArtType,
    season_id: int | None,
) -> None:
    async with isolated_session_factory() as session:
        session.add_all(
            [
                MediaItem(id=1, media_type=MediaType.SHOW, title="Requested show"),
                MediaItem(id=2, media_type=MediaType.SHOW, title="Other show"),
                Season(id=10, media_item_id=2, season_num=1),
            ]
        )
        await session.commit()

    with pytest.raises(NotFoundError, match="artwork target does not exist"):
        await build_matcher(Images()).match_item_art(
            item_id, art_type, season_id=season_id, include_overturedb=False
        )


async def _remote_item(database: Database, saved_url: str) -> None:
    """A title on the server with a saved poster and no local file."""
    async with database.write_session() as session:
        session.add(
            seed_asset(
                served_item(
                    id=1,
                    title="Remote",
                    media_type=MediaType.MOVIE,
                    server_item_id="srv-1",
                ),
                ArtType.POSTER,
                url=saved_url,
            )
        )


async def test_one_image_is_fetched_once_to_compare_it_with_the_art_in_place(
    build_matcher: Any,
) -> None:
    held, other = jpeg("red"), jpeg("blue")
    images = Images(originals={"held": held, "other": other, "text": b"no image"})
    matcher = build_matcher(images)
    in_place = ArtReference(
        "the local file",
        await matcher.image_workers.compute_from_bytes(held),
        compute_bytes_hash(held),
    )

    assert await matcher.compare(HOST + "held", in_place) == ImageComparison(
        distance=0, identical=True
    )
    assert not (await matcher.compare(HOST + "other", in_place)).identical
    assert images.fetched == ["held", "other"]
    for name in ("gone", "text"):
        with pytest.raises(UpstreamError, match="compare with the art in place"):
            await matcher.compare(HOST + name, in_place)
