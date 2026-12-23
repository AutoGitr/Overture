"""Collection artwork uses shared validation, storage, candidates, and matching."""

lazy import shutil
lazy from collections.abc import AsyncIterator, Callable, Mapping
lazy from io import BytesIO
lazy from pathlib import Path
lazy from typing import Any, override

lazy import httpx2
lazy import pytest
lazy from PIL import Image
lazy from pydantic import SecretStr

lazy from overture.config import Settings
lazy from overture.db.ledger import (
    ContentFacts,
    Destination,
    Evidence,
    Selection,
    confirm_delivery,
    missing_deliveries,
    observe,
    place,
    read_asset,
)
lazy from overture.db.models.asset import Asset
lazy from overture.db.models.catalog import CatalogCollection
lazy from overture.db.models.library import Library
lazy from overture.db.models.media_collection import CollectionLibrary, MediaCollection
lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.models.media_server import MediaServer
lazy from overture.db.models.settings import AppSettings
lazy from overture.db.session import Database
lazy from overture.domain import (
    ArtGeneration,
    ArtLanguageFilter,
    ArtSource,
    ArtStyle,
    ArtType,
    AssetStatus,
    CatalogMediaType,
    CollectionPosterStyle,
    DeliveryChannel,
    ImageSize,
    MediaType,
    ServerAsset,
    TmdbPersonRole,
)
lazy from overture.integrations.proxy import ProxyClientManager
lazy from overture.integrations.tmdb import TMDBClient
lazy from overture.media_servers.adapters import ProviderImageRequest
lazy from overture.media_servers.errors import MediaServerError
lazy from overture.media_servers.registry import ProviderRegistry
lazy from overture.repositories.collections import CollectionRepository
lazy from overture.schemas.art import ArtCandidate, SaveCollectionArtRequest
lazy from overture.schemas.criteria import (
    FilterGroup,
    SourceCondition,
    TmdbPersonSource,
)
lazy from overture.schemas.removal import AssetRemoval
lazy from overture.services.art.candidates import (
    MEMBER_BACKGROUNDS_TOTAL,
    ArtCandidates,
    CandidatePolicy,
    CandidateSources,
)
lazy from overture.services.art.matcher import ArtMatcher, CandidateComparison
lazy from overture.services.art.matcher_cache import ArtMatcherCache
lazy from overture.services.art.service import ArtService
lazy from overture.services.asset_reads import assets_read
lazy from overture.services.downloads.queue import DownloadQueue
lazy from overture.services.image_workers import ImageWorkers
lazy from overture.services.removal import AssetRemover
lazy from overture.services.storage.assets import AssetStorage
lazy from overture.services.storage.image_cache import ImageCache
lazy from overture.utils.art_urls import PublicArtUrl
lazy from overture.utils.errors import (
    ConflictError,
    InvalidRequestError,
    NotFoundError,
    OvertureError,
)
lazy from overture.utils.generated_art import FONT_FILES, font_coverage, render_art
lazy from overture.utils.image import THUMB_EXTENSION
lazy from overture.utils.image_fetch import FetchedImage
lazy from overture.utils.time import utc_now
lazy from tests.helpers.asset_run_helpers import enable_catalog
lazy from tests.helpers.collection_fakes import (
    FakeCollections,
    Provider,
)
lazy from tests.helpers.collection_helpers import (
    managing_rule,
    shown_on_server,
    stored_collection,
)
lazy from tests.helpers.factories import seed_asset, server_ref
lazy from tests.helpers.mediux import no_mediux
lazy from tests.helpers.runtime_helpers import (
    NoopProviderRegistry,
    RecordingPublisher,
    art_service,
    unused,
)

URL = "https://image.tmdb.org/t/p/original/collection.jpg"
TPDB = "https://theposterdb.com/api/assets/2503"


class Hashes(ImageWorkers):
    def __init__(self) -> None:
        pass

    @override
    async def compute_from_bytes(self, image_bytes: bytes) -> str:
        return "a" * 64


class RemoteImages(ArtMatcherCache):
    """Every link leads to one image."""

    def __init__(self, data: bytes) -> None:
        self._data = data

    @override
    async def fetch(self, url: str) -> FetchedImage:
        return FetchedImage(self._data, "image/jpeg")


class Matcher(ArtMatcher):
    """Finds every candidate close to the reference, and *image* behind its link."""

    def __init__(self, image: bytes = b"") -> None:
        self.image_workers = Hashes()
        self._cache = RemoteImages(image)

    @override
    async def match_candidates(
        self,
        reference_phash: str,
        candidates: list[ArtCandidate],
        threshold: int = 0,
        reference_width: int = 0,
    ) -> CandidateComparison:
        assert reference_phash == "a" * 64
        assert threshold == 5
        close = [each.model_copy(update={"hamming": 0}) for each in candidates]
        return CandidateComparison(close, 0, len(candidates), 0)


class Candidates(ArtCandidates):
    def __init__(self) -> None:
        pass

    @override
    async def gather_collection(
        self, collection: MediaCollection, art_type: ArtType, policy: CandidatePolicy
    ) -> CandidateSources:
        return CandidateSources(
            {"tmdb": [ArtCandidate(url=URL, width=200, height=300)]}
        )


class Images(ProxyClientManager):
    def __init__(self, data: bytes) -> None:
        self.client = httpx2.AsyncClient(
            transport=httpx2.MockTransport(
                lambda _: httpx2.Response(
                    200, content=data, headers={"Content-Type": "image/jpeg"}
                )
            )
        )

    @override
    async def get_client(self, url: str | None = None) -> httpx2.AsyncClient:
        return self.client


class ArtCollections(FakeCollections):
    """Collections whose uploaded art is recorded on the server."""

    def __init__(self, server: ArtProvider) -> None:
        super().__init__(server)
        self._art_server = server

    @override
    async def upload_art(
        self,
        server_collection_id: str,
        art_type: ArtType,
        image_bytes: bytes,
        mime_type: str,
    ) -> None:
        assert server_collection_id == "box"
        self._art_server.uploads.append((art_type, image_bytes, mime_type))


class ArtProvider(Provider):
    def __init__(self, app_config: Settings) -> None:
        super().__init__(app_config)
        self.uploads: list[tuple[ArtType, bytes, str]] = []
        self.collections = ArtCollections(self)

    @override
    async def build_collection_image_request(
        self,
        server_item_id: str,
        art_type: ArtType,
        size: ImageSize | None,
        *,
        current_url: str,
    ) -> ProviderImageRequest:
        return ProviderImageRequest(URL, {})

    @override
    async def get_collection_image_url(
        self, server_collection_id: str, art_type: ArtType
    ) -> str | None:
        return f"https://plex.test/library/metadata/box/thumb/{len(self.uploads)}"


async def test_collection_art_upload_records_validated_bytes_and_shared_slot(
    tmp_path: Path,
    database: Database,
    app_config: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    data = BytesIO()
    Image.new("RGB", (200, 300), "red").save(data, format="JPEG")
    image_bytes = data.getvalue()
    images = Images(image_bytes)
    provider = ArtProvider(app_config)
    publisher = RecordingPublisher()

    async def public(_url: str) -> bool:
        return False

    monkeypatch.setattr("overture.services.art.choice.is_private_url", public)
    monkeypatch.setattr("overture.utils.image_fetch.is_private_url", public)
    async with database.write_session() as session:
        session.add(
            stored_collection(
                id=1,
                server_item_id="box",
                media_type=MediaType.MOVIE,
                title="Saga",
                tmdb_collection_id=10,
                last_synced_at=utc_now(),
            )
        )
        await session.flush()
        session.add(managing_rule(1))
    image_cache = ImageCache(
        tmp_path / "images", tmp_path / "uploads", workers=ImageWorkers(1)
    )
    service = art_service(
        app_config=app_config,
        database=database,
        asset_storage=AssetStorage(app_config=app_config),
        matcher=Matcher(image_bytes),
        image_workers=Hashes(),
        downloads=unused(DownloadQueue),
        publisher=publisher,
        provider_registry=NoopProviderRegistry(provider),
        candidates=Candidates(),
        image_clients=images,
        image_cache=image_cache,
        remover=AssetRemover(
            asset_storage=AssetStorage(app_config=app_config),
            provider_registry=NoopProviderRegistry(provider),
            database=database,
        ),
    )
    try:
        sources = await service.collections.sources(1, ArtType.POSTER)
        assert sources.sources["tmdb"][0].url == URL
        await service.collections.save(
            1,
            ArtType.POSTER,
            SaveCollectionArtRequest(
                url=URL,
                width=200,
                height=300,
                poster_style=CollectionPosterStyle.INDIVIDUAL,
            ),
        )
        assert provider.uploads == [(ArtType.POSTER, image_bytes, "image/jpeg")]
        # Its thumbnail is rendered as it is kept, as every kept original's is.
        assert (
            len(list((tmp_path / "images" / "thumbs").rglob(f"*{THUMB_EXTENSION}")))
            == 1
        )
        async with database.read_session() as session:
            row = await CollectionRepository(session).get(1)
            assert row is not None
            slot = read_asset(row, ServerAsset.POSTER)
            assert slot.url == URL
            assert slot.poster_style is CollectionPosterStyle.INDIVIDUAL
            assert (slot.fingerprint, slot.width, slot.height) == ("a" * 64, 200, 300)
            assert slot.collection_id == 1
            assert slot.media_item_id is None
            # The image route reads the path the server lists after the upload.
            assert (
                server_ref(row, ServerAsset.POSTER)
                == "https://plex.test/library/metadata/box/thumb/1"
            )
        assert publisher.events[-1] == (
            "collection.updated",
            {"collection_id": 1, "titles": False},
        )
        with pytest.raises(InvalidRequestError, match="poster style"):
            await service.collections.save(
                1, ArtType.POSTER, SaveCollectionArtRequest(url=URL)
            )
        # Client dimensions cannot disguise actual landscape bytes as a poster.
        with pytest.raises(InvalidRequestError, match="aspect ratio"):
            await service.collections.save(
                1,
                ArtType.BACKGROUND,
                SaveCollectionArtRequest(url=URL, width=1920, height=1080),
            )
        assert len(provider.uploads) == 1
        # The image Overture uploaded is what the server shows, as a local
        # file is an item's: candidates are compared with it.
        result = await service.collections.match(1, ArtType.POSTER, 5)
        assert result.reference == "local_file"
        assert result.total_compared == 1
        assert [match.perfect_match for match in result.matches] == [True]
        await service.collections.remove(1, ArtType.POSTER, AssetRemoval())
        async with database.read_session() as session:
            cleared = await CollectionRepository(session).get(1)
            assert cleared is not None
            assert read_asset(cleared, ServerAsset.POSTER).url is None
            # The copy still shows what it was last seen showing.
            assert server_ref(cleared, ServerAsset.POSTER) is not None
            [copy] = read_asset(cleared, ServerAsset.POSTER).deliveries
            assert copy.observed_hash is not None
        assert len(provider.uploads) == 1
        with pytest.raises(InvalidRequestError, match="posters and backgrounds"):
            await service.collections.sources(1, ArtType.SEASON_POSTER)
        with pytest.raises(NotFoundError, match="Collection not found"):
            await service.collections.save(
                404,
                ArtType.POSTER,
                SaveCollectionArtRequest(
                    url=URL, poster_style=CollectionPosterStyle.INDIVIDUAL
                ),
            )
    finally:
        await images.client.aclose()


@pytest.mark.parametrize("held", [False, True])
async def test_adopting_a_collection_image_keeps_it_delivered_without_an_upload(
    held: bool,
    tmp_path: Path,
    database: Database,
    app_config: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Without content of its own, the link becomes what the lead copy shows."""
    data = BytesIO()
    Image.new("RGB", (200, 300), "red").save(data, format="JPEG")
    images = Images(data.getvalue())
    provider = ArtProvider(app_config)

    async def public(_url: str) -> bool:
        return False

    monkeypatch.setattr("overture.utils.image_fetch.is_private_url", public)
    async with database.write_session() as session:
        row = stored_collection(
            id=1,
            server_item_id="box",
            media_type=MediaType.MOVIE,
            title="Saga",
            tmdb_collection_id=10,
            last_synced_at=utc_now(),
        )
        shown_on_server(row, poster="/library/metadata/box/thumb/7")
        if held:
            seed_asset(
                row,
                ServerAsset.POSTER,
                upload_hash="kept",
                file_hash="kept",
                fingerprint="a" * 64,
            )
            part = row.libraries[0]
            confirm_delivery(
                row,
                ServerAsset.POSTER,
                Destination(
                    part.server_id, part.server_item_id, DeliveryChannel.UPLOAD
                ),
                ref="/library/metadata/box/thumb/7",
            )
        session.add(row)
        await session.flush()
        session.add(managing_rule(1))
    service = art_service(
        app_config=app_config,
        database=database,
        asset_storage=AssetStorage(app_config=app_config),
        matcher=Matcher(),
        image_workers=Hashes(),
        downloads=unused(DownloadQueue),
        publisher=RecordingPublisher(),
        provider_registry=NoopProviderRegistry(provider),
        candidates=Candidates(),
        image_clients=images,
        image_cache=ImageCache(
            tmp_path / "images", tmp_path / "uploads", workers=ImageWorkers(1)
        ),
        remover=unused(AssetRemover),
    )
    try:
        matched = await service.collections.match(1, ArtType.POSTER, 5)
        assert matched.reference == ("local_file" if held else "media_server")
        assert await service.collections.adopt(
            1,
            ArtType.POSTER,
            PublicArtUrl(URL),
            CollectionPosterStyle.INDIVIDUAL,
            planned=Selection(upload_hash="kept") if held else None,
        )
        # The selection is now the link: a run that compared before it was saved
        # leaves it.
        assert not await service.collections.adopt(
            1,
            ArtType.POSTER,
            PublicArtUrl("https://images.test/other.jpg"),
            CollectionPosterStyle.INDIVIDUAL,
            planned=Selection(upload_hash="kept") if held else None,
        )
    finally:
        await images.client.aclose()

    async with database.read_session() as session:
        saved = await CollectionRepository(session).get(1)
        assert saved is not None
    poster = read_asset(saved, ServerAsset.POSTER)
    assert poster.url == URL
    assert poster.status is AssetStatus.COMPLETE
    assert missing_deliveries(poster) == []
    assert poster.content_hash == ("kept" if held else poster.content_hash)
    assert server_ref(saved, ServerAsset.POSTER) == "/library/metadata/box/thumb/7"
    assert provider.uploads == []


async def test_an_uploaded_collection_image_is_shown_from_the_cache_and_sent_again(
    tmp_path: Path, database: Database, app_config: Settings
) -> None:
    data = BytesIO()
    Image.new("RGB", (200, 300), "blue").save(data, format="PNG")
    image_bytes = data.getvalue()
    provider = ArtProvider(app_config)
    async with database.write_session() as session:
        session.add(
            stored_collection(
                id=1,
                server_item_id="box",
                media_type=MediaType.MOVIE,
                title="Saga",
                last_synced_at=utc_now(),
            )
        )
        await session.flush()
        session.add(managing_rule(1))
    service = art_service(
        app_config=app_config,
        database=database,
        asset_storage=AssetStorage(app_config=app_config),
        matcher=Matcher(),
        image_workers=ImageWorkers(app_config.IMAGE_WORKERS),
        downloads=unused(DownloadQueue),
        publisher=RecordingPublisher(),
        provider_registry=NoopProviderRegistry(provider),
        candidates=Candidates(),
        image_clients=unused(ProxyClientManager),
        image_cache=ImageCache(
            tmp_path / "images", tmp_path / "uploads", workers=ImageWorkers(1)
        ),
        remover=AssetRemover(
            asset_storage=AssetStorage(app_config=app_config),
            provider_registry=NoopProviderRegistry(provider),
            database=database,
        ),
    )

    upload = await service.uploads.store(image_bytes)
    await service.collections.save(
        1, ArtType.POSTER, SaveCollectionArtRequest(upload_hash=upload.upload_hash)
    )

    assert provider.uploads == [(ArtType.POSTER, image_bytes, "image/png")]
    async with database.read_session() as session:
        row = await CollectionRepository(session).get(1)
        assert row is not None
        artwork = assets_read(row)
    assert (
        artwork.poster.source,
        artwork.poster.content_hash,
    ) == (
        ArtSource.UPLOAD,
        upload.upload_hash,
    )
    assert artwork.poster.status == "complete"
    thumb = await service.collections.local_image(
        1, ArtType.POSTER, ImageSize.DISPLAY, upload.upload_hash
    )
    assert thumb.media_type == "image/avif"
    with pytest.raises(NotFoundError, match="Collection image not found"):
        await service.collections.local_image(1, ArtType.BACKGROUND, None, None)

    await service.collections.reupload(1, ArtType.POSTER)
    assert provider.uploads[-1] == (ArtType.POSTER, image_bytes, "image/png")

    # A sync saw another image on the server and forgot the one uploaded;
    # the selection still names it, so it is sent and recorded again.
    async with database.write_session() as session:
        row = await CollectionRepository(session).get(1)
        assert row is not None
        part = row.libraries[0]
        copy = Destination(part.server_id, part.server_item_id, DeliveryChannel.UPLOAD)
        observe(row, ServerAsset.POSTER, copy, Evidence.DIFFERENT, ref="/other")
        session.add(row)
    await service.collections.reupload(1, ArtType.POSTER)
    assert len(provider.uploads) == 3
    async with database.read_session() as session:
        row = await CollectionRepository(session).get(1)
        assert row is not None
        assert assets_read(row).poster.content_hash == upload.upload_hash


async def test_an_inactive_collection_records_its_art_for_the_sync_that_restores_it(
    database: Database, app_config: Settings, tmp_path: Path
) -> None:
    provider = ArtProvider(app_config)
    async with database.write_session() as session:
        session.add(
            stored_collection(
                id=2,
                server_item_id=None,
                media_type=MediaType.MOVIE,
                title="Inactive",
                last_synced_at=utc_now(),
            )
        )
        await session.flush()
        session.add(managing_rule(2))
    service = art_service(
        app_config=app_config,
        database=database,
        asset_storage=AssetStorage(app_config=app_config),
        matcher=Matcher(),
        image_workers=ImageWorkers(app_config.IMAGE_WORKERS),
        downloads=unused(DownloadQueue),
        publisher=RecordingPublisher(),
        provider_registry=NoopProviderRegistry(provider),
        candidates=Candidates(),
        image_clients=unused(ProxyClientManager),
        image_cache=ImageCache(
            tmp_path / "images", tmp_path / "uploads", workers=ImageWorkers(1)
        ),
        remover=AssetRemover(
            asset_storage=AssetStorage(app_config=app_config),
            provider_registry=NoopProviderRegistry(provider),
            database=database,
        ),
    )
    await service.collections.save(
        2, ArtType.POSTER, SaveCollectionArtRequest(generated=ArtStyle.DARK)
    )

    assert provider.uploads == []
    async with database.read_session() as session:
        row = await session.get(MediaCollection, 2)
    assert row is not None
    slot = read_asset(row, ServerAsset.POSTER)
    assert slot.generated_style is ArtStyle.DARK
    assert slot.upload_hash is not None
    assert slot.content_hash == slot.upload_hash
    assert server_ref(row, ServerAsset.POSTER) is None


async def test_collection_candidates_share_source_policy_and_catalog_toggle(
    database: Database, app_config: Settings
) -> None:
    class Tmdb(TMDBClient):
        def __init__(self) -> None:
            self.fail = False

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
            assert media_type is CatalogMediaType.COLLECTION
            assert tmdb_id == 10
            if self.fail:
                raise ValueError("TMDB unavailable")
            return [
                ArtCandidate(url=URL, width=200, height=300),
                ArtCandidate(
                    url="https://example.test/square.jpg", width=200, height=200
                ),
            ]

    class Server(ArtProvider):
        @override
        async def get_art_candidates(
            self, server_id: str, art_type: ArtType
        ) -> list[ArtCandidate]:
            return [ArtCandidate(url=URL, width=200, height=300)]

    app_config.TMDB_READ_ACCESS_TOKEN = SecretStr("key")
    tmdb = Tmdb()
    candidates = ArtCandidates(
        database=database,
        provider_registry=NoopProviderRegistry(Server(app_config)),
        tmdb_client=tmdb,
        mediux=no_mediux(),
        app_config=app_config,
    )
    row = stored_collection(
        id=1,
        server_item_id="box",
        media_type=MediaType.MOVIE,
        tmdb_collection_id=10,
    )
    policy = CandidatePolicy.of(AppSettings())
    disabled = await candidates.gather_collection(row, ArtType.POSTER, policy)
    assert [candidate.url for candidate in disabled.by_source["tmdb"]] == [URL]
    assert disabled.by_source["overturedb"] == []
    async with database.write_session() as session:
        session.add(
            CatalogCollection(
                tmdb_id=10,
                title="Saga",
                poster_url_individual=URL,
                poster_url_matte=TPDB,
            )
        )
    async with database.write_session() as session:
        await enable_catalog(session)
    policy = CandidatePolicy.of(AppSettings(skip_media_server_tmdb_urls=True))
    enabled = await candidates.gather_collection(row, ArtType.POSTER, policy)
    assert list(enabled.by_source) == ["tmdb", "Plex", "mediux", "overturedb"]
    # TMDB keeps every image it offers, marked with OvertureDB's poster style
    # when OvertureDB holds it; OvertureDB offers its own styles, the
    # collection's first, and the server drops what they already offer.
    assert [
        (candidate.url, candidate.poster_style)
        for candidate in enabled.by_source["overturedb"]
    ] == [
        (URL, CollectionPosterStyle.INDIVIDUAL),
        (TPDB, CollectionPosterStyle.MATTE),
    ]
    assert [
        (candidate.url, candidate.poster_style)
        for candidate in enabled.by_source["tmdb"]
    ] == [(URL, CollectionPosterStyle.INDIVIDUAL)]
    assert enabled.by_source["Plex"] == []
    assert [c.url for c in enabled.flat()] == [URL, TPDB]
    tmdb.fail = True
    partial = await candidates.gather_collection(row, ArtType.POSTER, policy)
    assert partial.by_source["tmdb"] == []
    assert partial.by_source["overturedb"][0].url == URL
    assert len(partial.errors) == 1

    row.tmdb_collection_id = None
    assert (
        await candidates.gather_collection(row, ArtType.POSTER, policy)
        == CandidateSources()
    )


async def test_generated_art_is_offered_chosen_and_generated_again_for_a_new_title(
    tmp_path: Path, database: Database, app_config: Settings
) -> None:
    provider = ArtProvider(app_config)
    async with database.write_session() as session:
        session.add(
            stored_collection(
                id=1,
                server_item_id="box",
                media_type=MediaType.MOVIE,
                title="Saga",
                group="Franchises",
                last_synced_at=utc_now(),
            )
        )
        await session.flush()
        session.add(managing_rule(1))
    service = art_service(
        app_config=app_config,
        database=database,
        asset_storage=AssetStorage(app_config=app_config),
        matcher=Matcher(),
        image_workers=ImageWorkers(app_config.IMAGE_WORKERS),
        downloads=unused(DownloadQueue),
        publisher=RecordingPublisher(),
        provider_registry=NoopProviderRegistry(provider),
        candidates=Candidates(),
        image_clients=unused(ProxyClientManager),
        image_cache=ImageCache(
            tmp_path / "images", tmp_path / "uploads", workers=ImageWorkers(1)
        ),
        remover=AssetRemover(
            asset_storage=AssetStorage(app_config=app_config),
            provider_registry=NoopProviderRegistry(provider),
            database=database,
        ),
    )

    offered = (await service.collections.sources(1, ArtType.POSTER)).sources
    # A grouped collection's poster is offered under its group, then alone.
    assert [
        (candidate.generated, candidate.title_only)
        for candidate in offered[ArtSource.GENERATED]
    ] == [(style, False) for style in ArtStyle] + [(style, True) for style in ArtStyle]
    backgrounds = (await service.collections.sources(1, ArtType.BACKGROUND)).sources
    assert [
        (candidate.generated, candidate.title_only)
        for candidate in backgrounds[ArtSource.GENERATED]
    ] == [(style, False) for style in ArtStyle]
    with pytest.raises(InvalidRequestError, match="Only posters"):
        await service.collections.save(
            1,
            ArtType.BACKGROUND,
            SaveCollectionArtRequest(generated=ArtStyle.DARK, title_only=True),
        )
    # What matching compares never includes art to generate.
    assert (
        ArtSource.GENERATED
        not in (await service.collections.found(1, ArtType.POSTER)).sources
    )
    preview = await service.collections.preview(
        1, ArtType.POSTER, ArtGeneration(ArtStyle.DARK)
    )
    assert Image.open(BytesIO(preview)).size == (2000, 3000)

    await service.collections.save(
        1, ArtType.POSTER, SaveCollectionArtRequest(generated=ArtStyle.DARK)
    )
    assert provider.uploads == [(ArtType.POSTER, preview, "image/png")]
    async with database.read_session() as session:
        row = await CollectionRepository(session).get(1)
        assert row is not None
        assert assets_read(row).poster.source == ArtSource.GENERATED

    # Generated art is kept in the cache, which can be deleted: it is drawn again.
    assert not (tmp_path / "uploads").exists()
    shutil.rmtree(tmp_path / "images")
    shown = await service.collections.local_image(1, ArtType.POSTER, None, None)
    assert Path(shown.path).is_relative_to(tmp_path / "images" / "originals")
    shutil.rmtree(tmp_path / "images")
    await service.collections.reupload(1, ArtType.POSTER)
    assert provider.uploads[-1] == (ArtType.POSTER, preview, "image/png")
    del provider.uploads[1:]

    # The same title generates the same image, which stays on the server as it is.
    await service.collections.regenerate(1, ArtType.POSTER, resend=False)
    assert len(provider.uploads) == 1
    async with database.write_session() as session:
        renamed = await CollectionRepository(session).get(1)
        assert renamed is not None
        renamed.title = "Trilogy"
        session.add(renamed)
    await service.collections.regenerate(1, ArtType.POSTER, resend=False)
    assert len(provider.uploads) == 2
    assert provider.uploads[-1][1] != preview


def test_generated_art_is_the_same_for_the_same_title() -> None:
    first = render_art(ArtType.BACKGROUND, ArtStyle.LIGHT, "Studio Ghibli", "Studios")
    assert first == render_art(
        ArtType.BACKGROUND, ArtStyle.LIGHT, "Studio Ghibli", "Studios"
    )
    assert Image.open(BytesIO(first)).size == (3840, 2160)
    # Art without a title is the style's colours alone.
    untitled = render_art(ArtType.BACKGROUND, ArtStyle.LIGHT)
    assert untitled not in {first, render_art(ArtType.BACKGROUND, ArtStyle.DARK)}
    # A title without a heading is generated alone, with no rule above it.
    alone = render_art(ArtType.POSTER, ArtStyle.DARK, "Sagas")
    assert alone != render_art(ArtType.POSTER, ArtStyle.DARK, "Sagas", "Sagas")


def test_generated_gradients_are_dithered_rather_than_banded() -> None:
    background = Image.open(BytesIO(render_art(ArtType.BACKGROUND, ArtStyle.DARK)))
    width, height = background.size
    # A band is a run of rows of one level; the dark gradient spans about 17
    # levels over 2160 rows, so undithered bands would be over 100 rows tall.
    band = 0
    longest = 0
    previous = b""
    for y in range(height):
        row = background.crop((0, y, 8, y + 1)).tobytes()
        band = band + 1 if row == previous else 1
        longest = max(longest, band)
        previous = row
    assert longest < 16
    assert width == 3840


@pytest.mark.parametrize(
    "title",
    [
        "100 Years of Olympic Films: 1912\u20132012",
        "Amélie “Ghibli” — Ωμέγα Ёлки… № ½ € ★ ♫ 🎬",
        "千と千尋の神隠し スタジオジブリ 스튜디오 지브리 宫崎骏",
        "سلسلة أفلام الرعب עברית हिन्दी ภาษาไทย",
    ],
)
def test_bundled_fonts_draw_every_character_of_a_title(title: str) -> None:
    missing = {
        char
        for char in title
        if not any(ord(char) in font_coverage(name) for name in FONT_FILES)
    }
    assert not missing
    assert Image.open(BytesIO(render_art(ArtType.POSTER, ArtStyle.DARK, title)))


async def test_generated_backgrounds_never_show_text_and_title_only_posters_stay_so(
    database: Database, app_config: Settings, tmp_path: Path
) -> None:
    provider = ArtProvider(app_config)
    async with database.write_session() as session:
        session.add(
            stored_collection(
                id=1,
                server_item_id="box",
                media_type=MediaType.MOVIE,
                title="Saga",
                last_synced_at=utc_now(),
            )
        )
        await session.flush()
        session.add(managing_rule(1))
    service = art_service(
        app_config=app_config,
        database=database,
        asset_storage=AssetStorage(app_config=app_config),
        matcher=Matcher(),
        image_workers=ImageWorkers(app_config.IMAGE_WORKERS),
        downloads=unused(DownloadQueue),
        publisher=RecordingPublisher(),
        provider_registry=NoopProviderRegistry(provider),
        candidates=Candidates(),
        image_clients=unused(ProxyClientManager),
        image_cache=ImageCache(
            tmp_path / "images", tmp_path / "uploads", workers=ImageWorkers(1)
        ),
        remover=AssetRemover(
            asset_storage=AssetStorage(app_config=app_config),
            provider_registry=NoopProviderRegistry(provider),
            database=database,
        ),
    )

    await service.collections.save(
        1,
        ArtType.BACKGROUND,
        SaveCollectionArtRequest(generated=ArtStyle.ACCENT),
    )
    await service.collections.save(
        1,
        ArtType.POSTER,
        SaveCollectionArtRequest(generated=ArtStyle.DARK, title_only=True),
    )
    async with database.write_session() as session:
        row = await CollectionRepository(session).get(1)
        assert row is not None
        slot = read_asset(row, ServerAsset.POSTER)
        assert (slot.generated_style, slot.generated_title_only) == (
            ArtStyle.DARK,
            True,
        )
        row.title = "Renamed"
        session.add(row)
    await service.collections.regenerate(1, ArtType.BACKGROUND, resend=False)
    await service.collections.regenerate(1, ArtType.POSTER, resend=False)

    # The background shows no title, so a new one leaves it as it is.
    assert [art_type for art_type, *_ in provider.uploads] == [
        ArtType.BACKGROUND,
        ArtType.POSTER,
        ArtType.POSTER,
    ]
    assert provider.uploads[0][1] == render_art(ArtType.BACKGROUND, ArtStyle.ACCENT)
    assert provider.uploads[-1][1] == render_art(
        ArtType.POSTER, ArtStyle.DARK, "Renamed"
    )


async def test_member_backgrounds_are_the_largest_of_each_member_and_of_all(
    database: Database, app_config: Settings
) -> None:
    class Tmdb(TMDBClient):
        def __init__(self) -> None:
            pass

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
            assert art_type is ArtType.BACKGROUND
            if tmdb_id == 99:
                raise ValueError("TMDB unavailable")
            # Twelve 16:9 backgrounds, member 1's the largest of all.
            return [
                ArtCandidate(
                    url=f"https://image.tmdb.org/t/p/original/{tmdb_id}-{size}.jpg",
                    width=(width := 1920 + 16 * (size + 12 * tmdb_id)),
                    height=width * 9 // 16,
                )
                for size in range(12)
            ]

    app_config.TMDB_READ_ACCESS_TOKEN = SecretStr("key")
    candidates = ArtCandidates(
        database=database,
        provider_registry=NoopProviderRegistry(),
        tmdb_client=Tmdb(),
        mediux=no_mediux(),
        app_config=app_config,
    )
    members = [(MediaType.MOVIE, tmdb_id) for tmdb_id in (*range(1, 12), 99)]

    offered = await candidates.member_backgrounds(
        "Saga", members, CandidatePolicy.of(AppSettings())
    )

    assert len(offered) == MEMBER_BACKGROUNDS_TOTAL
    sizes = [(c.width or 0) * (c.height or 0) for c in offered]
    assert sizes == sorted(sizes, reverse=True)
    # Each member offers only its ten largest: its two smallest never appear.
    assert not any(c.url.endswith(("-0.jpg", "-1.jpg")) for c in offered)
    assert offered[0].url.endswith("/11-11.jpg")


class DeletingProvider(ArtProvider):
    """A server that deletes artwork, and can refuse every request."""

    def __init__(self, app_config: Settings, server_id: int, *, fails: bool) -> None:
        super().__init__(app_config)
        self.server_id = server_id
        self.fails = fails
        self.deleted_art: list[tuple[str, ArtType]] = []
        self.collections = RefusingCollections(self)

    @override
    async def delete_art(self, server_id: str, art_type: ArtType) -> None:
        if self.fails:
            raise MediaServerError("The server refused the request")
        self.deleted_art.append((server_id, art_type))


class RefusingCollections(ArtCollections):
    def __init__(self, server: DeletingProvider) -> None:
        super().__init__(server)
        self._deleting = server

    @override
    async def upload_art(
        self,
        server_collection_id: str,
        art_type: ArtType,
        image_bytes: bytes,
        mime_type: str,
    ) -> None:
        if self._deleting.fails:
            raise MediaServerError("The server refused the request")
        await super().upload_art(server_collection_id, art_type, image_bytes, mime_type)


class TwoServers(NoopProviderRegistry):
    """Servers 1 and 2, each with a copy of the collection."""

    def __init__(self, first: ArtProvider, second: ArtProvider) -> None:
        super().__init__(first)
        self._second = second

    @override
    def get(self, server_id: int) -> Any:
        return self._second if server_id == 2 else super().get(server_id)

    @override
    def configured_server_id(self, server_id: int) -> bool:
        return server_id in {1, 2}

    @override
    def server_ids(self) -> list[int]:
        return [1, 2]


async def _on_two_servers(
    tmp_path: Path,
    database: Database,
    app_config: Settings,
    registry: TwoServers,
    publisher: RecordingPublisher | None = None,
) -> ArtService:
    """Store a collection whose poster both servers' copies show."""
    async with database.write_session() as session:
        session.add(MediaServer(id=2, key="other", title="Other", identity="jf:o"))
        await session.flush()
        session.add(
            Library(id="2:library", media_type=MediaType.MOVIE, server_id=2, title="M")
        )
        await session.flush()
        row = stored_collection(
            id=1,
            server_item_id="box",
            media_type=MediaType.MOVIE,
            title="Saga",
            last_synced_at=utc_now(),
        )
        row.libraries.append(
            CollectionLibrary(
                server_id=2,
                collection_id=0,
                library_id="2:library",
                media_type=MediaType.MOVIE,
                server_item_id="box",
                criteria=row.libraries[0].criteria,
            )
        )
        place(
            row,
            ServerAsset.POSTER,
            [Destination(server, "box", DeliveryChannel.UPLOAD) for server in (1, 2)],
        )
        seed_asset(row, ServerAsset.POSTER, upload_hash="kept", file_hash="kept")
        session.add(row)
        await session.flush()
        session.add(managing_rule(1))
    storage = AssetStorage(app_config=app_config)
    return art_service(
        app_config=app_config,
        database=database,
        asset_storage=storage,
        matcher=unused(ArtMatcher),
        image_workers=ImageWorkers(app_config.IMAGE_WORKERS),
        downloads=unused(DownloadQueue),
        publisher=publisher or RecordingPublisher(),
        provider_registry=registry,
        candidates=unused(ArtCandidates),
        image_clients=unused(ProxyClientManager),
        image_cache=ImageCache(
            tmp_path / "images", tmp_path / "uploads", workers=ImageWorkers(1)
        ),
        remover=AssetRemover(
            asset_storage=storage, provider_registry=registry, database=database
        ),
    )


async def _poster(database: Database) -> Asset:
    async with database.read_session() as session:
        saved = await CollectionRepository(session).get(1)
        assert saved is not None
    return read_asset(saved, ServerAsset.POSTER)


UPDATED = ("collection.updated", {"collection_id": 1, "titles": False})


def _missing_from(poster: Asset) -> list[int | None]:
    return [copy.server_id for copy in missing_deliveries(poster)]


async def test_deleting_collection_art_deletes_every_copys(
    tmp_path: Path, database: Database, app_config: Settings
) -> None:
    servers = [DeletingProvider(app_config, number, fails=False) for number in (1, 2)]
    service = await _on_two_servers(
        tmp_path,
        database,
        app_config,
        TwoServers(*servers),
    )

    await service.collections.remove(
        1, ArtType.POSTER, AssetRemoval(forget=False, delete_from_server=True)
    )

    assert [server.deleted_art for server in servers] == [[("box", ArtType.POSTER)]] * 2
    assert _missing_from(await _poster(database)) == [1, 2]


async def test_a_copy_that_deleted_its_art_before_another_failed_is_recorded(
    tmp_path: Path, database: Database, app_config: Settings
) -> None:
    publisher = RecordingPublisher()
    service = await _on_two_servers(
        tmp_path,
        database,
        app_config,
        TwoServers(
            DeletingProvider(app_config, 1, fails=False),
            DeletingProvider(app_config, 2, fails=True),
        ),
        publisher,
    )

    with pytest.raises(MediaServerError):
        await service.collections.remove(
            1, ArtType.POSTER, AssetRemoval(delete_from_server=True)
        )

    poster = await _poster(database)
    # The removal failed, so the selection stays; the sync sends it back.
    assert poster.upload_hash == "kept"
    assert _missing_from(poster) == [1]
    assert publisher.events == [UPDATED]


async def test_art_a_copy_took_before_another_failed_is_recorded_as_chosen(
    tmp_path: Path, database: Database, app_config: Settings
) -> None:
    publisher = RecordingPublisher()
    plex = ArtProvider(app_config)
    service = await _on_two_servers(
        tmp_path,
        database,
        app_config,
        TwoServers(plex, DeletingProvider(app_config, 2, fails=True)),
        publisher,
    )

    data = BytesIO()
    Image.new("RGB", (200, 300), "green").save(data, format="PNG")
    upload = await service.uploads.store(data.getvalue())

    with pytest.raises(MediaServerError):
        await service.collections.save(
            1, ArtType.POSTER, SaveCollectionArtRequest(upload_hash=upload.upload_hash)
        )

    poster = await _poster(database)
    assert len(plex.uploads) == 1
    assert poster.upload_hash == upload.upload_hash
    assert publisher.events == [UPDATED]
    assert _missing_from(poster) == [2]


@pytest.fixture
def poster_bytes() -> bytes:
    data = BytesIO()
    Image.new("RGB", (200, 300), "red").save(data, format="JPEG")
    return data.getvalue()


type MakeArt = Callable[..., ArtService]


@pytest.fixture
async def make_art(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    poster_bytes: bytes,
    database: Database,
    app_config: Settings,
) -> AsyncIterator[MakeArt]:
    """Build the art services over one image every link serves."""

    async def public(_url: str) -> bool:
        return False

    monkeypatch.setattr("overture.services.art.choice.is_private_url", public)
    monkeypatch.setattr("overture.utils.image_fetch.is_private_url", public)
    images = Images(poster_bytes)

    def make(registry: ProviderRegistry) -> ArtService:
        storage = AssetStorage(app_config=app_config)
        return art_service(
            app_config=app_config,
            database=database,
            asset_storage=storage,
            matcher=Matcher(),
            image_workers=Hashes(),
            downloads=unused(DownloadQueue),
            publisher=RecordingPublisher(),
            provider_registry=registry,
            candidates=Candidates(),
            image_clients=images,
            image_cache=ImageCache(
                tmp_path / "images", tmp_path / "uploads", workers=ImageWorkers(1)
            ),
            remover=AssetRemover(
                asset_storage=storage, provider_registry=registry, database=database
            ),
        )

    yield make
    await images.client.aclose()


async def _store(
    database: Database,
    *,
    managed: bool = True,
    asset: Mapping[str, Any] | None = None,
    **fields: Any,
) -> None:
    async with database.write_session() as session:
        row = stored_collection(
            id=1,
            server_item_id="box",
            title="Saga",
            last_synced_at=utc_now(),
            **fields,
        )
        shown_on_server(row)
        if asset is not None:
            seed_asset(row, ServerAsset.POSTER, **asset)
        session.add(row)
        await session.flush()
        if managed:
            session.add(managing_rule(1))


async def test_a_media_servers_image_is_uploaded_without_a_link_to_keep(
    make_art: MakeArt, poster_bytes: bytes, database: Database, app_config: Settings
) -> None:
    await _store(
        database,
        asset={"url": URL, "poster_style": CollectionPosterStyle.INDIVIDUAL},
    )
    provider = ArtProvider(app_config)
    service = make_art(NoopProviderRegistry(provider))

    await service.collections.apply(
        1,
        ArtType.POSTER,
        SaveCollectionArtRequest(
            url="http://127.0.0.1:32400/library/metadata/5/thumb/1",
            poster_style=CollectionPosterStyle.INDIVIDUAL,
        ),
    )

    assert [data for _, data, _ in provider.uploads] == [poster_bytes]
    poster = await _poster(database)
    assert poster.url is None
    assert poster.content_hash is not None


async def test_an_image_the_cache_lost_is_fetched_again_from_its_link(
    make_art: MakeArt, poster_bytes: bytes, database: Database, app_config: Settings
) -> None:
    await _store(
        database,
        asset={
            "url": URL,
            "poster_style": CollectionPosterStyle.INDIVIDUAL,
            "file_hash": "lost",
        },
    )
    provider = ArtProvider(app_config)

    await make_art(NoopProviderRegistry(provider)).collections.reupload(
        1, ArtType.POSTER
    )

    assert [data for _, data, _ in provider.uploads] == [poster_bytes]


async def test_an_upload_the_cache_lost_cannot_be_sent_shown_or_compared(
    make_art: MakeArt, database: Database, app_config: Settings
) -> None:
    await _store(
        database,
        asset={"upload_hash": "lost", "file_hash": "lost"},
        tmdb_collection_id=10,
    )
    art = make_art(NoopProviderRegistry(ArtProvider(app_config))).collections

    with pytest.raises(ConflictError, match="holds no image to send"):
        await art.reupload(1, ArtType.POSTER)
    with pytest.raises(NotFoundError, match="Collection image not found"):
        await art.local_image(1, ArtType.POSTER, None, None)
    with pytest.raises(OvertureError):
        await art.match(1, ArtType.POSTER, 5)


async def test_a_fingerprint_is_not_saved_for_content_replaced_meanwhile(
    make_art: MakeArt,
    monkeypatch: pytest.MonkeyPatch,
    database: Database,
    app_config: Settings,
) -> None:
    await _store(database, asset={"upload_hash": "old", "file_hash": "old"})
    service = make_art(NoopProviderRegistry(ArtProvider(app_config)))

    async def facts(content_hash: str) -> ContentFacts:
        async with database.write_session() as session:
            row = await session.get_one(MediaCollection, 1)
            seed_asset(row, ServerAsset.POSTER, upload_hash="new", file_hash="new")
            session.add(row)
        return ContentFacts(content_hash, fingerprint="a" * 64)

    monkeypatch.setattr(service.uploads, "facts", facts)
    async with database.read_session() as session:
        row = await session.get_one(MediaCollection, 1)

    uploaded = await service.collections.uploaded(row, ArtType.POSTER)

    assert uploaded == ContentFacts("old", fingerprint="a" * 64)
    poster = await _poster(database)
    assert (poster.content_hash, poster.fingerprint) == ("new", None)


async def test_a_collection_without_an_image_or_a_rule_refuses_what_needs_one(
    make_art: MakeArt, database: Database, app_config: Settings
) -> None:
    await _store(database, managed=False)
    art = make_art(NoopProviderRegistry(ArtProvider(app_config))).collections
    link = SaveCollectionArtRequest(
        url=URL, poster_style=CollectionPosterStyle.INDIVIDUAL
    )

    with pytest.raises(ConflictError):
        await art.save(1, ArtType.POSTER, link)
    with pytest.raises(InvalidRequestError, match="Set a TMDB collection ID"):
        await art.match(1, ArtType.POSTER, 5)
    with pytest.raises(InvalidRequestError, match="no image to adopt"):
        await art.adopt(1, ArtType.POSTER, PublicArtUrl(URL), None, planned=None)
    async with database.write_session() as session:
        row = await session.get_one(MediaCollection, 1)
        row.tmdb_collection_id = 10
        session.add(row)
    with pytest.raises(InvalidRequestError, match="no image to match"):
        await art.match(1, ArtType.POSTER, 5)


async def test_a_failure_before_any_copy_changed_records_nothing(
    tmp_path: Path, database: Database, app_config: Settings, poster_bytes: bytes
) -> None:
    publisher = RecordingPublisher()
    service = await _on_two_servers(
        tmp_path,
        database,
        app_config,
        TwoServers(
            DeletingProvider(app_config, 1, fails=True),
            DeletingProvider(app_config, 2, fails=False),
        ),
        publisher,
    )
    upload = await service.uploads.store(poster_bytes)

    with pytest.raises(MediaServerError):
        await service.collections.save(
            1, ArtType.POSTER, SaveCollectionArtRequest(upload_hash=upload.upload_hash)
        )
    with pytest.raises(MediaServerError):
        await service.collections.remove(
            1, ArtType.POSTER, AssetRemoval(delete_from_server=True)
        )

    assert (await _poster(database)).upload_hash == "kept"
    assert publisher.events == []


class Portraits(TMDBClient):
    """TMDB with one portrait for anyone and one background for anything."""

    def __init__(self) -> None:
        pass

    @override
    async def person_portraits(self, person_id: int) -> list[ArtCandidate]:
        return [ArtCandidate(url=URL, width=200, height=300)]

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
        return [ArtCandidate(url=URL, width=1920, height=1080)]


class Server(ArtProvider):
    @override
    async def get_art_candidates(
        self, server_id: str, art_type: ArtType
    ) -> list[ArtCandidate]:
        size = (200, 300) if art_type is ArtType.POSTER else (1920, 1080)
        return [
            ArtCandidate(
                url=f"https://plex.test/{server_id}.jpg", width=size[0], height=size[1]
            )
        ]


async def test_a_persons_collection_is_offered_portraits_and_each_servers_art(
    database: Database, app_config: Settings
) -> None:
    app_config.TMDB_READ_ACCESS_TOKEN = SecretStr("key")
    candidates = ArtCandidates(
        database=database,
        provider_registry=NoopProviderRegistry(Server(app_config)),
        tmdb_client=Portraits(),
        mediux=no_mediux(),
        app_config=app_config,
    )
    criteria = FilterGroup(
        conditions=[
            SourceCondition(
                source=TmdbPersonSource(person_id=5, roles=[TmdbPersonRole.ACTOR])
            )
        ]
    ).model_dump(mode="json")
    row = stored_collection(id=1, server_item_id="box", title="Someone")
    row.libraries[0].criteria = criteria
    for server_id, library, copy in ((1, "1:other", "again"), (9, "9:gone", "away")):
        row.libraries.append(
            CollectionLibrary(
                server_id=server_id,
                collection_id=1,
                library_id=library,
                media_type=MediaType.MOVIE,
                server_item_id=copy,
                criteria=criteria,
            )
        )

    found = await candidates.gather_collection(
        row, ArtType.POSTER, CandidatePolicy.of(AppSettings())
    )
    alone = await candidates.gather_collection(
        row,
        ArtType.POSTER,
        CandidatePolicy.of(AppSettings(disable_media_server_art=True)),
    )

    assert {name: [c.url for c in art] for name, art in found.by_source.items()} == {
        "tmdb": [URL],
        "Plex": ["https://plex.test/box.jpg"],
        "overturedb": [],
    }
    assert "Plex" not in alone.by_source
    # Only TMDB has portraits.
    app_config.TMDB_READ_ACCESS_TOKEN = SecretStr("")
    without = await candidates.gather_collection(
        row, ArtType.POSTER, CandidatePolicy.of(AppSettings())
    )
    assert "tmdb" not in without.by_source


async def test_overturedb_offers_a_collections_background(
    database: Database, app_config: Settings
) -> None:
    async with database.write_session() as session:
        session.add(CatalogCollection(tmdb_id=10, title="Saga", background_url=URL))
        session.add(CatalogCollection(tmdb_id=11, title="Bare"))
        await enable_catalog(session)
    candidates = ArtCandidates(
        database=database,
        provider_registry=NoopProviderRegistry(),
        tmdb_client=unused(TMDBClient),
        mediux=no_mediux(),
        app_config=app_config,
    )

    offered = [
        (
            await candidates.gather_collection(
                stored_collection(id=1, tmdb_collection_id=tmdb_id),
                ArtType.BACKGROUND,
                CandidatePolicy.of(AppSettings(disable_media_server_art=True)),
            )
        ).by_source["overturedb"]
        for tmdb_id in (10, 11)
    ]

    assert [[art.url for art in found] for found in offered] == [[URL], []]


async def test_backgrounds_of_members_need_tmdb_and_members(
    database: Database, app_config: Settings
) -> None:
    candidates = ArtCandidates(
        database=database,
        provider_registry=NoopProviderRegistry(),
        tmdb_client=Portraits(),
        mediux=no_mediux(),
        app_config=app_config,
    )
    policy = CandidatePolicy.of(AppSettings())
    members = [(MediaType.MOVIE, 1)]

    assert await candidates.member_backgrounds("Saga", members, policy) == []
    app_config.TMDB_READ_ACCESS_TOKEN = SecretStr("key")
    assert await candidates.member_backgrounds("Saga", [], policy) == []
    [offered] = await candidates.member_backgrounds("Saga", members, policy)
    assert offered.url == URL


async def test_a_season_tmdb_has_no_number_for_is_offered_no_art(
    database: Database, app_config: Settings
) -> None:
    app_config.TMDB_READ_ACCESS_TOKEN = SecretStr("key")
    candidates = ArtCandidates(
        database=database,
        provider_registry=NoopProviderRegistry(),
        tmdb_client=Portraits(),
        mediux=no_mediux(),
        app_config=app_config,
    )
    show = MediaItem(id=1, media_type=MediaType.SHOW, title="Show", tmdb_id=1)

    async def offered(settings: AppSettings) -> dict[str, list[ArtCandidate]]:
        found = await candidates.gather(
            show,
            ArtType.SEASON_POSTER,
            season_id=None,
            season_num=None,
            policy=CandidatePolicy.of(settings),
            include_overturedb=False,
        )
        return found.by_source

    assert await offered(AppSettings()) == {"tmdb": [], "mediux": []}
    # Mediux is not asked at all while it is off.
    assert await offered(AppSettings(mediux_art=False)) == {"tmdb": []}
