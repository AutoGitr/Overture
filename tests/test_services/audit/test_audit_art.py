"""Comparing local artwork files with the images a media server shows."""

lazy import io
lazy from datetime import date
lazy from pathlib import Path
lazy from typing import override

lazy import httpx2
lazy import pytest
lazy from PIL import Image

lazy from overture.db.ledger import (
    ContentFacts,
    Destination,
    confirm_delivery,
    read_asset,
    record_content,
)
lazy from overture.db.models.collection_rule import CollectionRule
lazy from overture.db.models.library import Library
lazy from overture.db.models.media_collection import CollectionLibrary, MediaCollection
lazy from overture.db.session import Database
lazy from overture.domain import (
    ArtType,
    AssetStatus,
    DeliveryChannel,
    ImageSize,
    MediaType,
    ServerAsset,
    ServerType,
)
lazy from overture.media_servers.errors import MediaServerError
lazy from overture.repositories.collections import CollectionRepository
lazy from overture.schemas.audit import (
    AuditRequest,
    AuditResult,
    AuditStatus,
)
lazy from overture.services.audit.compare import audit_target
lazy from overture.services.audit.work import (
    AuditTarget,
    plan_collection_audit,
)
lazy from overture.services.image_workers import ImageWorkers
lazy from overture.services.storage.image_cache import ImageCache
lazy from tests.helpers.audit_helpers import MakeContext, serving
lazy from tests.helpers.collection_helpers import shown_on_server, stored_collection
lazy from tests.helpers.factories import seed_asset
lazy from tests.helpers.http_mock import RecordingMockTransport
lazy from tests.helpers.media_servers import served_item
lazy from tests.helpers.runtime_helpers import (
    RecordingPublisher,
    cached,
)

POSTER = AuditTarget(ServerAsset.POSTER, collection_id=1)
SERVER_URL = "http://127.0.0.1:32400/library/metadata/s1/thumb/1"
#: The URL of an item on a server that does not answer.
UNREACHABLE = "unreachable"


def _poster(*, flipped: bool = False, image_format: str = "JPEG") -> bytes:
    """A gradient poster; flipped, it looks nothing like the original."""
    image = Image.linear_gradient("L").convert("RGB")
    if flipped:
        image = image.transpose(Image.Transpose.FLIP_TOP_BOTTOM)
    buffer = io.BytesIO()
    image.save(buffer, format=image_format)
    return buffer.getvalue()


class ArtProvider:
    """A media server whose one item shows the poster at *url*."""

    def __init__(self, url: str | None) -> None:
        self.url = url

    async def current_image_url(
        self, server_item_id: str, art_type: ArtType
    ) -> str | None:
        assert (server_item_id, art_type) == ("s1", ArtType.POSTER)
        if self.url == UNREACHABLE:
            raise MediaServerError("Could not reach Plex")
        return self.url

    def get_download_headers(self, _url: str) -> dict[str, str]:
        return {"X-Plex-Token": "token"}


async def _audit(
    tmp_path: Path,
    *,
    database: Database,
    make_context: MakeContext,
    local: bytes | None = None,
    local_name: str = "poster.jpg",
    server_url: str | None = SERVER_URL,
    served: RecordingMockTransport | None = None,
    server_item_id: str | None = "s1",
) -> tuple[AuditResult, list[httpx2.Request]]:
    folder = tmp_path / "Alien (1979)"
    folder.mkdir()
    if local is not None:
        (folder / local_name).write_bytes(local)
    async with database.write_session() as session:
        session.add(
            served_item(
                id=1,
                media_type=MediaType.MOVIE,
                title="Alien",
                year=1979,
                folder_path=str(folder),
                server_item_id=server_item_id,
            )
        )
    transport = served or serving(None)
    context = make_context(ArtProvider(server_url), transport=transport)
    [result] = await audit_target(AuditTarget(ServerAsset.POSTER, 1), context=context)
    return result, transport.requests


async def test_the_same_image_on_the_server_is_a_visual_match(
    tmp_path: Path,
    *,
    database: Database,
    make_context: MakeContext,
) -> None:
    result, requests = await _audit(
        tmp_path,
        database=database,
        make_context=make_context,
        local=_poster(),
        served=serving(_poster()),
    )

    assert (result.status, result.reason, result.hamming) == (
        AuditStatus.PHASH_MATCH,
        "The server shows this image",
        0,
    )
    assert result.title == "Alien"
    assert result.server_image_present
    assert result.local_path == str(tmp_path / "Alien (1979)" / "poster.jpg")
    assert [request.headers["X-Plex-Token"] for request in requests] == ["token"]


async def test_a_png_poster_matches_the_servers_jpeg_of_it(
    tmp_path: Path,
    *,
    database: Database,
    make_context: MakeContext,
) -> None:
    result, _ = await _audit(
        tmp_path,
        database=database,
        make_context=make_context,
        local=_poster(image_format="PNG"),
        local_name="poster.png",
        served=serving(_poster()),
    )

    assert (result.status, result.hamming) == (AuditStatus.PHASH_MATCH, 0)
    assert result.local_path == str(tmp_path / "Alien (1979)" / "poster.png")


async def test_a_different_image_on_the_server_reports_its_distance(
    tmp_path: Path,
    *,
    database: Database,
    make_context: MakeContext,
) -> None:
    result, _ = await _audit(
        tmp_path,
        database=database,
        make_context=make_context,
        local=_poster(),
        served=serving(_poster(flipped=True)),
    )

    assert result.status is AuditStatus.PHASH_MISMATCH
    assert result.hamming is not None
    assert result.hamming > 0
    assert result.reason == "The server shows another image"


@pytest.mark.parametrize(
    ("has_local", "server_item_id", "server_url", "status", "reason"),
    [
        (
            False,
            "s1",
            SERVER_URL,
            AuditStatus.LOCAL_MISSING,
            "Local art file is missing",
        ),
        (
            True,
            None,
            SERVER_URL,
            AuditStatus.UNRESOLVED_SERVER_ID,
            "Could not resolve media-server item ID",
        ),
        (
            True,
            "s1",
            None,
            AuditStatus.SERVER_MISSING,
            "Plex has no poster for it",
        ),
        # A server that does not answer is no evidence it has no poster.
        (
            True,
            "s1",
            UNREACHABLE,
            AuditStatus.ERROR,
            "Could not reach Plex",
        ),
    ],
)
async def test_an_image_that_cannot_be_compared_says_why(
    tmp_path: Path,
    has_local: bool,
    server_item_id: str | None,
    server_url: str | None,
    status: AuditStatus,
    reason: str,
    *,
    database: Database,
    make_context: MakeContext,
) -> None:
    result, requests = await _audit(
        tmp_path,
        database=database,
        make_context=make_context,
        local=_poster() if has_local else None,
        server_item_id=server_item_id,
        server_url=server_url,
    )

    assert (result.status, result.reason) == (status, reason)
    assert requests == []


async def test_a_server_image_that_fails_to_download_is_an_error(
    tmp_path: Path,
    *,
    database: Database,
    make_context: MakeContext,
) -> None:
    result, _ = await _audit(
        tmp_path,
        database=database,
        make_context=make_context,
        local=_poster(),
        served=RecordingMockTransport(lambda _request: httpx2.Response(503)),
    )

    assert result.status is AuditStatus.ERROR
    assert result.reason
    assert result.server_image_present


async def test_an_item_gone_from_the_library_is_an_error(
    make_context: MakeContext,
) -> None:
    [result] = await audit_target(
        AuditTarget(ServerAsset.POSTER, 404), context=make_context()
    )

    assert (result.status, result.reason) == (AuditStatus.ERROR, "Item not found")


class CollectionProvider(ArtProvider):
    """A media server showing one collection's poster at *url*."""

    server_type = ServerType.PLEX

    @override
    async def current_image_url(
        self, server_item_id: str, art_type: ArtType
    ) -> str | None:
        assert server_item_id == "box"
        return self.url

    async def collection_image_url(
        self,
        _server_item_id: str,
        _art_type: ArtType,
        _size: ImageSize | None,
        *,
        current_url: str,
    ) -> str:
        return current_url


async def _store_uploaded(
    tmp_path: Path, database: Database, row: MediaCollection, phash: str | None
) -> ImageCache:
    """Store *row* with a poster its server shows; return the cache holding it."""
    image_cache = ImageCache(
        tmp_path / "cache", tmp_path / "uploads", workers=ImageWorkers(1)
    )
    kept = await cached(image_cache, _poster())
    shown_on_server(row)
    seed_asset(
        row,
        ServerAsset.POSTER,
        upload_hash=kept.file_hash,
        file_hash=kept.file_hash,
        fingerprint=phash,
        width=256,
        height=256,
    )
    async with database.write_session() as session:
        session.add(row)
    return image_cache


async def test_a_collection_out_of_season_that_no_server_holds_is_not_audited(
    database: Database,
) -> None:
    async with database.write_session() as session:
        for collection_id, title, window, copy in [
            # Its sync took it off the servers until December.
            (1, "Christmas", ("12-01", "12-31"), None),
            # Out of season but kept on the server, so its image is compared.
            (2, "Halloween", ("10-01", "10-31"), "box"),
            # In season with no copy: a server is missing it.
            (3, "Summer", ("06-01", "08-31"), None),
        ]:
            row = stored_collection(
                id=collection_id,
                server_item_id=copy,
                title=title,
                rule=CollectionRule(
                    collection_id=collection_id,
                    active_start_mmdd=window[0],
                    active_end_mmdd=window[1],
                ),
            )
            seed_asset(row, ServerAsset.POSTER, upload_hash="h", file_hash="h")
            session.add(row)

    planned = await plan_collection_audit(
        AuditRequest(check_collections=True),
        database=database,
        today=date(2026, 7, 1),
    )

    assert planned == [
        AuditTarget(ServerAsset.POSTER, collection_id=2),
        AuditTarget(ServerAsset.POSTER, collection_id=3),
    ]


@pytest.mark.parametrize("recorded_phash", [True, False])
@pytest.mark.parametrize(
    ("served", "status"),
    [
        (_poster(), AuditStatus.PHASH_MATCH),
        (_poster(flipped=True), AuditStatus.PHASH_MISMATCH),
    ],
)
async def test_a_collection_image_overture_uploaded_is_compared_with_the_servers(
    tmp_path: Path,
    served: bytes,
    status: AuditStatus,
    *,
    recorded_phash: bool,
    database: Database,
    image_workers: ImageWorkers,
    make_context: MakeContext,
) -> None:
    phash = await image_workers.compute_from_bytes(_poster())
    image_cache = await _store_uploaded(
        tmp_path,
        database,
        stored_collection(id=1, server_item_id="box", title="Saga"),
        phash if recorded_phash else None,
    )
    publisher = RecordingPublisher()
    context = make_context(
        CollectionProvider(SERVER_URL),
        transport=serving(served),
        image_cache=image_cache,
        publisher=publisher,
    )

    [result] = await audit_target(POSTER, context=context)

    assert (result.collection_id, result.item_id, result.title) == (1, None, "Saga")
    assert result.status is status
    # What the audit found is recorded, as a sync records it.
    async with database.read_session() as session:
        row = await CollectionRepository(session).get(1)
    assert row is not None
    poster = read_asset(row, ServerAsset.POSTER)
    matched = status is AuditStatus.PHASH_MATCH
    assert poster.status is (AssetStatus.COMPLETE if matched else AssetStatus.PARTIAL)
    [copy] = poster.deliveries
    assert copy.observed_hash == (poster.content_hash if matched else None)

    # A second audit finds the same, so it announces nothing.
    await audit_target(POSTER, context=context)
    assert publisher.events == [
        ("collection.updated", {"collection_id": 1, "titles": False})
    ]


async def test_a_collection_without_an_upload_has_nothing_to_compare(
    database: Database, make_context: MakeContext
) -> None:
    async with database.write_session() as session:
        session.add(stored_collection(id=1, server_item_id="box", title="Saga"))

    [result] = await audit_target(POSTER, context=make_context())

    assert result.status is AuditStatus.LOCAL_MISSING


async def test_an_image_uploaded_during_the_audit_keeps_its_own_status(
    tmp_path: Path,
    *,
    database: Database,
    image_workers: ImageWorkers,
    make_context: MakeContext,
) -> None:
    phash = await image_workers.compute_from_bytes(_poster())
    image_cache = await _store_uploaded(
        tmp_path,
        database,
        stored_collection(id=1, server_item_id="box", title="Saga"),
        phash,
    )

    class RacingProvider(CollectionProvider):
        @override
        async def current_image_url(
            self, server_item_id: str, art_type: ArtType
        ) -> str | None:
            async with database.write_session() as session:
                current = await CollectionRepository(session).get(1)
                assert current is not None
                record_content(
                    current,
                    ServerAsset.POSTER,
                    ContentFacts("newer-upload", phash),
                )
                confirm_delivery(
                    current,
                    ServerAsset.POSTER,
                    Destination(1, "box", DeliveryChannel.UPLOAD),
                    ref="/thumb/new",
                )
                session.add(current)
            return None

    publisher = RecordingPublisher()
    context = make_context(
        RacingProvider(SERVER_URL), image_cache=image_cache, publisher=publisher
    )

    await audit_target(POSTER, context=context)

    async with database.read_session() as session:
        row = await CollectionRepository(session).get(1)
        assert row is not None
        assert read_asset(row, ServerAsset.POSTER).status is AssetStatus.COMPLETE
    assert publisher.events == []


async def test_a_cross_library_collection_copy_is_audited_once(
    tmp_path: Path,
    *,
    database: Database,
    image_workers: ImageWorkers,
    make_context: MakeContext,
) -> None:
    async with database.write_session() as session:
        session.add(
            Library(
                id="1:films", media_type=MediaType.MOVIE, server_id=1, title="Films"
            )
        )
    row = stored_collection(
        id=1, server_item_id="box", library_id="1:movies", title="Saga"
    )
    row.libraries.append(
        CollectionLibrary(
            server_id=1,
            collection_id=0,
            library_id="1:films",
            media_type=MediaType.MOVIE,
            server_item_id="box",
        )
    )
    image_cache = await _store_uploaded(
        tmp_path, database, row, await image_workers.compute_from_bytes(_poster())
    )
    context = make_context(
        CollectionProvider(SERVER_URL),
        transport=serving(_poster()),
        image_cache=image_cache,
    )

    [result] = await audit_target(POSTER, context=context)

    assert result.status is AuditStatus.PHASH_MATCH
