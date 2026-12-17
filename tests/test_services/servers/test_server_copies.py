"""Judging whether a server copy shows or plays what Overture holds."""

lazy import asyncio
lazy from pathlib import Path
lazy from typing import Any, cast

lazy import httpx2
lazy import pytest

lazy from overture.config import Settings
lazy from overture.db.ledger import (
    ContentFacts,
    Destination,
    Evidence,
    confirm_delivery,
    record_content,
)
lazy from overture.db.models.media_collection import MediaCollection
lazy from overture.domain import DeliveryChannel, MediaType, ServerAsset
lazy from overture.integrations.proxy import ProxyClientManager
lazy from overture.media_servers.adapters import ServerTheme
lazy from overture.media_servers.errors import MediaServerError
lazy from overture.services.image_workers import ImageWorkers
lazy from overture.services.servers import copies as server_copies
lazy from overture.services.servers.copies import ServerCopies
lazy from overture.services.storage.image_cache import ImageCache
lazy from overture.services.storage.uploads import ArtUploads
lazy from overture.utils.errors import ConflictError
lazy from overture.utils.time import utc_now
lazy from tests.helpers.collection_helpers import stored_collection
lazy from tests.helpers.http_mock import mock_client_factory
lazy from tests.helpers.media_servers import TEST_SERVER_ID
lazy from tests.helpers.runtime_helpers import (
    StaticImageClients,
    make_server_copies,
    unused,
)

PLEX_COPY = Destination(TEST_SERVER_ID, "c1", DeliveryChannel.UPLOAD)
URL = "http://plex.local:32400/library/metadata/c1/theme/1"


class Themes:
    """A server reporting one set of themes, or failing to."""

    def __init__(self, themes: list[ServerTheme] | None) -> None:
        self._themes = themes

    async def get_theme_songs(self, server_item_id: str) -> list[ServerTheme]:
        assert server_item_id == "c1"
        if self._themes is None:
            raise MediaServerError("Plex is not answering")
        return self._themes

    def get_download_headers(self, _url: str) -> dict[str, str]:
        return {}


@pytest.fixture
def copies(
    tmp_path: Path, app_config: Settings, monkeypatch: pytest.MonkeyPatch
) -> ServerCopies:
    """Server copies served as ``held``, whose audio hashes to its own text."""

    async def audio_hash(path: Path) -> str | None:
        return (await asyncio.to_thread(path.read_bytes)).decode()

    monkeypatch.setattr(server_copies, "audio_hash", audio_hash)
    factory, _ = mock_client_factory(
        lambda _request: httpx2.Response(200, content=b"held")
    )
    return make_server_copies(
        app_config=app_config,
        image_clients=StaticImageClients(factory()),
        config_dir=tmp_path,
    )


def _collection(
    fingerprint: str | None = None, *, delivered_ref: str | None = None
) -> MediaCollection:
    row = stored_collection(
        server_item_id="c1", media_type=MediaType.MOVIE, title="Saga"
    )
    record_content(row, ServerAsset.THEME, ContentFacts("hash", fingerprint))
    if delivered_ref is not None:
        confirm_delivery(
            row, ServerAsset.THEME, PLEX_COPY, ref=delivered_ref, at=utc_now()
        )
    return row


@pytest.mark.parametrize(
    ("fingerprint", "themes", "evidence"),
    [
        ("held", [ServerTheme(id="1", url=URL)], Evidence.SAME),
        ("other", [ServerTheme(id="1", url=URL)], Evidence.DIFFERENT),
        # What cannot be read is no evidence that the copy changed.
        (None, [ServerTheme(id="1", url=URL)], Evidence.UNKNOWN),
        ("held", [], Evidence.UNKNOWN),
        ("held", None, Evidence.UNKNOWN),
    ],
)
async def test_a_changed_theme_link_is_settled_by_the_audio(
    copies: ServerCopies,
    fingerprint: str | None,
    themes: list[ServerTheme] | None,
    evidence: Evidence,
) -> None:
    row = _collection(fingerprint, delivered_ref="old")
    provider = cast("Any", Themes(themes))

    assert await copies.theme_evidence(row, PLEX_COPY, provider, "new") is evidence


async def test_a_theme_link_alone_settles_what_it_can(copies: ServerCopies) -> None:
    provider = cast("Any", Themes(None))
    delivered = _collection("held", delivered_ref="ref")

    same = await copies.theme_evidence(delivered, PLEX_COPY, provider, "ref")
    assert same is Evidence.SAME
    for row, ref in ((None, "ref"), (delivered, None)):
        gone = await copies.theme_evidence(row, PLEX_COPY, provider, ref)
        assert gone is Evidence.DIFFERENT


async def test_an_image_overture_does_not_hold_has_no_fingerprint(
    copies: ServerCopies,
) -> None:
    row = stored_collection(
        server_item_id="c1", media_type=MediaType.MOVIE, title="Saga"
    )

    with pytest.raises(ConflictError, match="holds no image"):
        await copies.held_fingerprint(row, ServerAsset.POSTER)


async def test_an_image_that_cannot_be_judged_is_no_evidence(
    copies: ServerCopies, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Nor is a theme an image at all."""
    row = _collection("held")
    record_content(row, ServerAsset.POSTER, ContentFacts("hash", None))

    async def undecodable(_self: ArtUploads, upload_hash: str) -> ContentFacts:
        return ContentFacts(upload_hash, None)

    monkeypatch.setattr(ArtUploads, "facts", undecodable)
    judging = ServerCopies(
        image_workers=unused(ImageWorkers),
        image_clients=unused(ProxyClientManager),
        uploads=ArtUploads(
            image_cache=unused(ImageCache), image_workers=unused(ImageWorkers)
        ),
        config_dir=Path("/unused"),
    )
    provider = cast("Any", Themes(None))

    assert (
        await judging.image_evidence(
            row, ServerAsset.POSTER, PLEX_COPY, provider, "/thumb/1"
        )
        is Evidence.UNKNOWN
    )
    with pytest.raises(ValueError, match="Only artwork is an image"):
        await copies.image_evidence(row, ServerAsset.THEME, PLEX_COPY, provider, URL)


async def test_served_audio_that_cannot_be_read_is_no_evidence(
    copies: ServerCopies, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def unreadable(_path: Path) -> None:
        return None

    monkeypatch.setattr(server_copies, "audio_hash", unreadable)
    provider = cast("Any", Themes([ServerTheme(id="1", url=URL)]))

    evidence = await copies.theme_evidence(
        _collection("held"), PLEX_COPY, provider, "new"
    )

    assert evidence is Evidence.UNKNOWN
