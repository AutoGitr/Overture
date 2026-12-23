"""What an audit plans, and what it reports when nothing can be compared."""

lazy import asyncio
lazy from collections.abc import Awaitable, Callable, Sequence
lazy from datetime import date
lazy from pathlib import Path
lazy from typing import override

lazy import httpx2
lazy import pytest
lazy from PIL import Image

lazy from overture.config import Settings
lazy from overture.db.ledger import (
    ContentFacts,
    Destination,
    FileFacts,
    record_content,
    record_file,
)
lazy from overture.db.models.media_collection import MediaCollection
lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.models.season import Season
lazy from overture.db.session import Database
lazy from overture.domain import (
    ArtType,
    DeliveryChannel,
    JobKind,
    MediaType,
    ServerAsset,
    ServerType,
)
lazy from overture.media_servers.adapters import ServerTheme
lazy from overture.media_servers.jellyfin import JellyfinProvider
lazy from overture.media_servers.plex import PlexProvider
lazy from overture.schemas.audit import AuditRequest, AuditStatus
lazy from overture.schemas.common import Status
lazy from overture.services.art.collection_art import CollectionArtService
lazy from overture.services.audit import collection_assets, compare, themes
lazy from overture.services.audit.compare import audit_target
lazy from overture.services.audit.context import AuditContext
lazy from overture.services.audit.work import (
    AuditTarget,
    CollectionAuditTarget,
    plan_audit,
)
lazy from overture.services.downloads.theme import DownloadThemeHandler
lazy from overture.services.image_workers import ImageWorkers
lazy from overture.services.servers import copies as server_copies
lazy from overture.services.storage.assets import AssetStorage
lazy from overture.utils.errors import ConflictError
lazy from overture.utils.hashing import compute_bytes_hash
lazy from overture.utils.time import utc_now
lazy from tests.helpers.collection_helpers import stored_collection
lazy from tests.helpers.factories import JPEG, MP3, seed_asset, seed_theme
lazy from tests.helpers.http_mock import mock_client_factory
lazy from tests.helpers.media_servers import (
    TEST_SERVER_ID,
    configure,
    served_item,
    server_of,
)
lazy from tests.helpers.publishers import NullEventPublisher
lazy from tests.helpers.runtime_helpers import (
    JobProbe,
    NoopProviderRegistry,
    StaticImageClients,
    make_local_assets,
    make_runtime,
    make_server_copies,
    unused,
)

THEME_URL = "http://plex.local:32400/library/metadata/s1/theme"


class Server:
    """A media server that plays *themes* and shows one image per collection."""

    server_type = ServerType.PLEX

    def __init__(
        self,
        themes: Sequence[ServerTheme] = (),
        *,
        asked: Callable[[], Awaitable[None]] | None = None,
    ) -> None:
        self.themes = list(themes)
        self._asked = asked

    async def find_item_id(self, _item: MediaItem) -> str | None:
        return None

    async def get_theme_songs(self, _server_item_id: str) -> list[ServerTheme]:
        if self._asked is not None:
            await self._asked()
        return self.themes

    async def get_collection_image_url(self, _id: str, _art_type: ArtType) -> None:
        if self._asked is not None:
            await self._asked()

    async def get_active_art_url(self, _id: str, _art_type: ArtType) -> str | None:
        return None

    def get_download_headers(self, _url: str) -> dict[str, str]:
        return {}


class Uploads(CollectionArtService):
    """The collection art an audit compares: one answer for every image."""

    def __init__(self, answer: ContentFacts | Exception | None) -> None:
        self._answer = answer

    @override
    async def uploaded(
        self, row: MediaCollection, art_type: ArtType
    ) -> ContentFacts | None:
        if isinstance(self._answer, Exception):
            raise self._answer
        return self._answer


type MakeContext = Callable[..., AuditContext]


@pytest.fixture
def make_context(
    tmp_path: Path, app_config: Settings, database: Database
) -> MakeContext:
    def make(
        provider: object,
        *,
        art: CollectionArtService | None = None,
        served: bytes = b"",
    ) -> AuditContext:
        workers = ImageWorkers(app_config.IMAGE_WORKERS)
        factory, _transport = mock_client_factory(
            lambda _request: (
                httpx2.Response(200, content=served) if served else httpx2.Response(404)
            )
        )
        return AuditContext(
            provider_registry=NoopProviderRegistry(provider),
            asset_storage=AssetStorage(app_config=app_config),
            local_assets=make_local_assets(
                app_config=app_config, database=database, image_workers=workers
            ),
            image_workers=workers,
            database=database,
            collection_art=art or unused(CollectionArtService),
            server_copies=make_server_copies(
                app_config=app_config,
                image_clients=StaticImageClients(factory()),
                config_dir=tmp_path / "config",
                image_workers=workers,
            ),
            theme_handler=unused(DownloadThemeHandler),
            publisher=NullEventPublisher(),
        )

    return make


@pytest.fixture(autouse=True)
def audio(monkeypatch: pytest.MonkeyPatch) -> None:
    """Take a file's bytes as its audio, and every file to last a minute."""

    async def probe(_path: Path) -> float:
        return 60.0

    async def audio_hash(path: Path) -> str:
        return compute_bytes_hash(await asyncio.to_thread(path.read_bytes))

    for reader in (themes, collection_assets, server_copies):
        monkeypatch.setattr(reader, "ffprobe_duration", probe)
    for reader in (themes, server_copies):
        monkeypatch.setattr(reader, "audio_hash", audio_hash)


async def _store_movie(
    database: Database, folder: Path, *, server_item_id: str | None = "s1"
) -> None:
    await asyncio.to_thread(folder.mkdir, parents=True, exist_ok=True)
    async with database.write_session() as session:
        session.add(
            served_item(
                id=1,
                media_type=MediaType.MOVIE,
                title="Movie",
                folder_path=str(folder),
                server_item_id=server_item_id,
            )
        )


async def _store_collection(
    database: Database, *, server_item_id: str | None = "box", theme: bool = False
) -> None:
    async with database.write_session() as session:
        row = stored_collection(
            id=1,
            server_item_id=server_item_id,
            title="Saga",
            last_synced_at=utc_now(),
        )
        if theme:
            seed_theme(row, "yt-saga", content_hash="theme-bytes")
        else:
            seed_asset(row, ServerAsset.POSTER, upload_hash="up", file_hash="up")
        session.add(row)


@pytest.mark.parametrize(
    ("stored", "local", "server_item_id", "status"),
    [
        (False, False, None, AuditStatus.ERROR),
        (True, False, "s1", AuditStatus.LOCAL_MISSING),
        (True, True, None, AuditStatus.UNRESOLVED_SERVER_ID),
    ],
)
async def test_a_theme_that_cannot_be_compared_says_why(
    tmp_path: Path,
    database: Database,
    make_context: MakeContext,
    stored: bool,
    local: bool,
    server_item_id: str | None,
    status: AuditStatus,
) -> None:
    folder = tmp_path / "Movie"
    if stored:
        await _store_movie(database, folder, server_item_id=server_item_id)
    if local:
        (folder / "theme.mp3").write_bytes(MP3)

    [result] = await audit_target(AuditTarget(1), context=make_context(Server()))

    assert result.status is status


async def test_an_unrecorded_theme_is_read_once_for_every_theme_it_is_compared_with(
    tmp_path: Path, database: Database, make_context: MakeContext
) -> None:
    folder = tmp_path / "Movie"
    await _store_movie(database, folder)
    (folder / "theme.mp3").write_bytes(MP3)
    server = Server([ServerTheme(id=name, url=THEME_URL) for name in ("a", "b")])

    results = await audit_target(
        AuditTarget(1), context=make_context(server, served=b"other")
    )

    assert [result.status for result in results] == [AuditStatus.THEME_MISMATCH] * 2
    assert [result.local_duration for result in results] == [60.0, 60.0]


async def test_a_theme_deleted_during_the_audit_still_gets_a_result(
    tmp_path: Path, database: Database, make_context: MakeContext
) -> None:
    folder = tmp_path / "Movie"
    await _store_movie(database, folder)
    theme = folder / "theme.mp3"
    theme.write_bytes(MP3)
    async with database.write_session() as session:
        item = await session.get_one(MediaItem, 1)
        stat = theme.stat()
        record_file(
            item,
            ServerAsset.THEME,
            FileFacts("recorded", stat.st_mtime_ns, stat.st_size),
        )
        session.add(item)

    async def delete() -> None:
        theme.unlink()

    [result] = await audit_target(
        AuditTarget(1), context=make_context(Server(asked=delete))
    )

    assert result.status is AuditStatus.THEME_SERVER_MISSING


async def test_a_theme_of_unknown_length_is_only_called_different(
    tmp_path: Path, database: Database, make_context: MakeContext
) -> None:
    folder = tmp_path / "Movie"
    await _store_movie(database, folder)
    (folder / "theme.mp3").write_bytes(MP3)
    server = Server([ServerTheme(id="a", path="/elsewhere/theme.mp3")])

    [result] = await audit_target(AuditTarget(1), context=make_context(server))

    assert result.status is AuditStatus.THEME_MISMATCH
    assert result.reason == "Media server plays a different file"


@pytest.mark.parametrize("readable", [True, False])
async def test_a_local_image_is_fingerprinted_from_its_file_or_the_audit_says_why(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    database: Database,
    make_context: MakeContext,
    readable: bool,
) -> None:
    folder = tmp_path / "Movie"
    await _store_movie(database, folder)
    Image.new("RGB", (20, 30)).save(folder / "poster.jpg")
    context = make_context(Server())

    async def inspect(*_args: object) -> FileFacts | None:
        return FileFacts("hash", 1, 1) if readable else None

    monkeypatch.setattr(context.local_assets.inspector, "inspect", inspect)

    [result] = await audit_target(AuditTarget(1, ArtType.POSTER), context=context)

    assert (result.status, result.reason) == (
        (AuditStatus.SERVER_MISSING, "Plex has no poster for it")
        if readable
        else (AuditStatus.ERROR, "Local art file changed while it was read")
    )


@pytest.mark.parametrize(
    ("answer", "server_item_id", "reason"),
    [
        (ConflictError("It is gone"), "box", "It is gone"),
        (ContentFacts("up"), "box", "The uploaded image could not be decoded"),
        (
            ContentFacts("up", fingerprint="0" * 64),
            None,
            "The collection has no server copy",
        ),
    ],
)
async def test_a_collection_image_that_cannot_be_compared_says_why(
    database: Database,
    make_context: MakeContext,
    answer: ContentFacts | Exception,
    server_item_id: str | None,
    reason: str,
) -> None:
    await _store_collection(database, server_item_id=server_item_id)
    context = make_context(Server(), art=Uploads(answer))

    [result] = await audit_target(
        CollectionAuditTarget(1, ServerAsset.POSTER), context=context
    )

    assert result.reason == reason


async def test_a_collection_gone_from_the_library_is_an_error(
    make_context: MakeContext,
) -> None:
    for asset in (ServerAsset.POSTER, ServerAsset.THEME):
        [result] = await audit_target(
            CollectionAuditTarget(9, asset), context=make_context(Server())
        )
        assert result.reason == "Collection not found"


async def test_a_collection_deleted_during_its_audit_is_not_recorded(
    database: Database, make_context: MakeContext
) -> None:
    await _store_collection(database)

    async def delete() -> None:
        async with database.write_session() as session:
            await session.delete(await session.get_one(MediaCollection, 1))

    context = make_context(
        Server(asked=delete), art=Uploads(ContentFacts("up", fingerprint="0" * 64))
    )

    [result] = await audit_target(
        CollectionAuditTarget(1, ServerAsset.POSTER), context=context
    )

    assert result.status is AuditStatus.SERVER_MISSING


async def test_a_collection_theme_that_cannot_be_compared_says_why(
    database: Database, make_context: MakeContext, app_config: Settings
) -> None:
    target = CollectionAuditTarget(1, ServerAsset.THEME)
    provider = PlexProvider(
        server=server_of(app_config), server_id=TEST_SERVER_ID, app_config=app_config
    )
    await _store_collection(database, server_item_id=None)
    [no_theme] = await audit_target(target, context=make_context(provider))
    async with database.write_session() as session:
        row = await session.get_one(MediaCollection, 1)
        record_content(row, ServerAsset.THEME, ContentFacts("theme"))
        session.add(row)
    [no_copy] = await audit_target(target, context=make_context(provider))

    assert no_theme.status is AuditStatus.LOCAL_MISSING
    assert no_copy.status is AuditStatus.UNRESOLVED_SERVER_ID


async def test_an_uploaded_collection_theme_the_server_fails_to_send_is_unknown(
    monkeypatch: pytest.MonkeyPatch,
    database: Database,
    make_context: MakeContext,
    app_config: Settings,
) -> None:
    provider = PlexProvider(
        server=server_of(app_config), server_id=TEST_SERVER_ID, app_config=app_config
    )

    async def songs(_item_id: str) -> list[ServerTheme]:
        return [ServerTheme(id="1", url=THEME_URL)]

    monkeypatch.setattr(provider, "get_theme_songs", songs)
    async with database.write_session() as session:
        row = stored_collection(
            id=1, server_item_id="box", title="Saga", last_synced_at=utc_now()
        )
        seed_theme(
            row,
            "yt-saga",
            uploaded_as="theme/1",
            content_hash="theme",
            destination=Destination(TEST_SERVER_ID, "box", DeliveryChannel.UPLOAD),
        )
        record_content(
            row, ServerAsset.THEME, ContentFacts("theme", fingerprint="audio")
        )
        session.add(row)

    [result] = await audit_target(
        CollectionAuditTarget(1, ServerAsset.THEME), context=make_context(provider)
    )

    assert (result.status, result.reason) == (
        AuditStatus.THEME_UNKNOWN,
        "Could not download the media-server theme",
    )


async def test_a_collection_theme_file_that_cannot_be_read_is_unknown(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    database: Database,
    make_context: MakeContext,
    app_config: Settings,
) -> None:
    configure(app_config, type=ServerType.JELLYFIN, collections_path=tmp_path)
    (tmp_path / "Saga [boxset]").mkdir()
    provider = JellyfinProvider(
        server=server_of(app_config, ServerType.JELLYFIN),
        server_id=TEST_SERVER_ID,
        app_config=app_config,
    )
    async with database.write_session() as session:
        row = stored_collection(
            id=1,
            server_item_id="box",
            server_path="/config/collections/Saga [boxset]",
            title="Saga",
            last_synced_at=utc_now(),
        )
        session.add(
            seed_theme(
                row,
                "yt-saga",
                file_hash="theme",
                destination=Destination(TEST_SERVER_ID, "box", DeliveryChannel.FILE),
            )
        )

    def refuse(*_args: object) -> None:
        raise ConflictError("The folder is locked")

    monkeypatch.setattr(collection_assets, "inspect_theme_file", refuse)

    [result] = await audit_target(
        CollectionAuditTarget(1, ServerAsset.THEME), context=make_context(provider)
    )

    assert (result.status, result.reason) == (
        AuditStatus.THEME_UNKNOWN,
        "The folder is locked",
    )


async def test_an_audit_compares_the_files_under_the_selected_folders(
    tmp_path: Path, app_config: Settings, database: Database
) -> None:
    movie, show, other = (tmp_path / name for name in ("m/Movie", "s/Show", "x/Other"))
    for folder in (movie, show, other):
        folder.mkdir(parents=True)
        (folder / "poster.jpg").write_bytes(JPEG)
    (show / "season01-poster.jpg").write_bytes(JPEG)
    async with database.write_session() as session:
        for identity, media_type, folder in (
            (1, MediaType.MOVIE, movie),
            (2, MediaType.SHOW, show),
            (3, MediaType.MOVIE, other),
        ):
            session.add(
                served_item(
                    id=identity,
                    media_type=media_type,
                    title=folder.name,
                    folder_path=str(folder),
                    server_item_id=f"s{identity}",
                )
            )
        await session.flush()
        session.add(Season(id=5, media_item_id=2, season_num=1, episode_count=3))
    read: list[int] = []

    async def note(count: int) -> None:
        read.append(count)

    planned = await plan_audit(
        AuditRequest(
            movie_folders=[str(movie.parent)],
            show_folders=[str(show.parent)],
            check_themes=False,
        ),
        make_local_assets(app_config=app_config, database=database),
        database=database,
        chunk=1,
        read=note,
    )

    assert planned == [
        AuditTarget(1, ArtType.POSTER),
        AuditTarget(2, ArtType.POSTER),
        AuditTarget(2, ArtType.SEASON_POSTER, 5),
    ]
    assert sum(read) == 3


@pytest.mark.parametrize("stopped", [True, False])
async def test_a_collection_the_audit_fails_on_leaves_the_run_going(
    monkeypatch: pytest.MonkeyPatch,
    database: Database,
    make_context: MakeContext,
    stopped: bool,
) -> None:
    await _store_collection(database)
    probe = JobProbe(JobKind.AUDIT, database)

    async def fail(*_args: object, **_kwargs: object) -> None:
        if stopped:
            probe.request_stop()
        raise ConflictError("It is gone")

    monkeypatch.setattr(compare, "audit_collection_art", fail)

    await compare.run_audit(
        AuditRequest(check_collections=True),
        probe.context,
        audit_context=make_context(Server()),
        today=date(2026, 1, 1),
    )

    payload = probe.terminal().payload
    assert probe.terminal().event == ("audit.stopped" if stopped else "audit.completed")
    assert payload.log_targets == ({} if stopped else {"Error": 1})


async def test_the_service_starts_one_audit_at_a_time(
    tmp_path: Path, app_config: Settings, database: Database
) -> None:
    await _store_movie(database, tmp_path / "movies" / "Movie")
    runtime = make_runtime(
        app_config=app_config,
        database=database,
        config_dir=tmp_path,
        provider_registry=NoopProviderRegistry(Server()),
    )

    assert (await runtime.audit.start(AuditRequest())).status is Status.STARTED
    await runtime.background_jobs.audit.wait_idle()

    assert runtime.background_jobs.audit.final_snapshot is not None
