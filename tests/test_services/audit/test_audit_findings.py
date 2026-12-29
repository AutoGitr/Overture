"""What an audit plans, and what it reports when nothing can be compared."""

lazy import asyncio
lazy from collections.abc import Awaitable, Callable, Sequence
lazy from dataclasses import replace
lazy from datetime import date
lazy from pathlib import Path
lazy from typing import override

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
    LifecycleStatus,
    MediaType,
    ServerAsset,
    ServerType,
)
lazy from overture.media_servers.adapters import ServerTheme
lazy from overture.media_servers.jellyfin.provider import JellyfinProvider
lazy from overture.media_servers.plex.provider import PlexProvider
lazy from overture.schemas.audit import AuditRequest, AuditStatus
lazy from overture.schemas.common import Status
lazy from overture.services.audit import collection_assets, compare, themes, work
lazy from overture.services.audit.compare import audit_target
lazy from overture.services.audit.work import (
    AuditTarget,
    plan_audit,
)
lazy from overture.services.collection_policy.locks import collection_lock
lazy from overture.services.servers import copies as server_copies
lazy from overture.services.servers.copies import ServerCopies
lazy from overture.utils.errors import ConflictError
lazy from overture.utils.hashing import compute_bytes_hash
lazy from tests.helpers.audit_helpers import MakeContext, serving
lazy from tests.helpers.collection_helpers import stored_collection
lazy from tests.helpers.factories import JPEG, MP3, seed_asset, seed_theme
lazy from tests.helpers.media_servers import (
    TEST_SERVER_ID,
    configure,
    served_item,
    server_of,
)
lazy from tests.helpers.runtime_helpers import (
    JobProbe,
    NoopProviderRegistry,
    make_local_assets,
    make_runtime,
    run_findings,
)
lazy from tests.helpers.waits import waits_for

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

    async def get_theme_songs(self, _server_item_id: str) -> list[ServerTheme]:
        if self._asked is not None:
            await self._asked()
        return self.themes

    async def current_image_url(self, _id: str, _art_type: ArtType) -> None:
        if self._asked is not None:
            await self._asked()

    def get_download_headers(self, _url: str) -> dict[str, str]:
        return {}


class HeldImages(ServerCopies):
    """The images an audit compares copies with: one answer for every image."""

    def __init__(self, answer: tuple[str, str] | Exception | None) -> None:
        self._answer = answer

    @override
    async def held_image(
        self, row: MediaCollection, art_type: ArtType
    ) -> tuple[str, str] | None:
        if isinstance(self._answer, Exception):
            raise self._answer
        return self._answer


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

    [result] = await audit_target(
        AuditTarget(ServerAsset.THEME, 1), context=make_context(Server())
    )

    assert result.status is status


async def test_an_unrecorded_theme_is_read_once_for_every_theme_it_is_compared_with(
    tmp_path: Path, database: Database, make_context: MakeContext
) -> None:
    folder = tmp_path / "Movie"
    await _store_movie(database, folder)
    (folder / "theme.mp3").write_bytes(MP3)
    server = Server([ServerTheme(id=name, url=THEME_URL) for name in ("a", "b")])

    results = await audit_target(
        AuditTarget(ServerAsset.THEME, 1),
        context=make_context(server, transport=serving(b"other")),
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
        AuditTarget(ServerAsset.THEME, 1), context=make_context(Server(asked=delete))
    )

    assert result.status is AuditStatus.THEME_SERVER_MISSING


async def test_a_theme_of_unknown_length_is_only_called_different(
    tmp_path: Path, database: Database, make_context: MakeContext
) -> None:
    folder = tmp_path / "Movie"
    await _store_movie(database, folder)
    (folder / "theme.mp3").write_bytes(MP3)
    server = Server([ServerTheme(id="a", path="/elsewhere/theme.mp3")])

    [result] = await audit_target(
        AuditTarget(ServerAsset.THEME, 1), context=make_context(server)
    )

    assert result.status is AuditStatus.THEME_MISMATCH
    assert result.reason == "Media server plays a different file"


@pytest.mark.parametrize(
    ("facts", "reason"),
    [
        (None, "Local art file changed while it was read"),
        (
            FileFacts("hash", 1, 1),
            "Local art file is not an image Overture can read",
        ),
    ],
)
async def test_a_local_image_without_a_fingerprint_is_an_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    database: Database,
    make_context: MakeContext,
    facts: FileFacts | None,
    reason: str,
) -> None:
    folder = tmp_path / "Movie"
    await _store_movie(database, folder)
    Image.new("RGB", (20, 30)).save(folder / "poster.jpg")
    context = make_context(Server())

    async def inspect(*_args: object) -> FileFacts | None:
        return facts

    monkeypatch.setattr(context.local_assets.inspector, "inspect", inspect)

    [result] = await audit_target(AuditTarget(ServerAsset.POSTER, 1), context=context)

    assert (result.status, result.reason) == (AuditStatus.ERROR, reason)


@pytest.mark.parametrize(
    ("answer", "server_item_id", "reason"),
    [
        (ConflictError("It is gone"), "box", "It is gone"),
        (("0" * 64, "up"), None, "The collection has no server copy"),
    ],
)
async def test_a_collection_image_that_cannot_be_compared_says_why(
    database: Database,
    make_context: MakeContext,
    answer: tuple[str, str] | Exception,
    server_item_id: str | None,
    reason: str,
) -> None:
    await _store_collection(database, server_item_id=server_item_id)
    context = make_context(Server(), copies=HeldImages(answer))

    [result] = await audit_target(
        AuditTarget(ServerAsset.POSTER, collection_id=1), context=context
    )

    assert result.reason == reason


async def test_a_server_left_out_of_the_run_is_not_compared(
    tmp_path: Path, database: Database, make_context: MakeContext
) -> None:
    folder = tmp_path / "Movie"
    await _store_movie(database, folder)
    (folder / "theme.mp3").write_bytes(MP3)
    await _store_collection(database)

    async def asked() -> None:
        raise AssertionError("The server was asked")

    context = replace(
        make_context(Server(asked=asked), copies=HeldImages(("0" * 64, "up"))),
        servers=frozenset(),
    )

    for target in (
        AuditTarget(ServerAsset.THEME, 1),
        AuditTarget(ServerAsset.POSTER, collection_id=1),
    ):
        [result] = await audit_target(target, context=context)
        assert result.status is AuditStatus.UNRESOLVED_SERVER_ID


async def test_a_season_is_named_with_its_show(
    tmp_path: Path, database: Database, make_context: MakeContext
) -> None:
    folder = tmp_path / "Show"
    folder.mkdir()
    async with database.write_session() as session:
        session.add(
            served_item(
                id=1, media_type=MediaType.SHOW, title="Show", folder_path=str(folder)
            )
        )
        await session.flush()
        session.add(Season(id=5, media_item_id=1, season_num=2, episode_count=3))

    [held] = await audit_target(
        AuditTarget(ServerAsset.SEASON_POSTER, 1, 5), context=make_context()
    )
    [gone] = await audit_target(
        AuditTarget(ServerAsset.SEASON_POSTER, 1, 6), context=make_context()
    )

    assert (held.title, held.season_num) == ("Show S02", 2)
    assert held.status is AuditStatus.LOCAL_MISSING
    assert (gone.status, gone.reason) == (AuditStatus.ERROR, "Season not found")


async def test_a_collection_gone_from_the_library_is_an_error(
    make_context: MakeContext,
) -> None:
    for asset in (ServerAsset.POSTER, ServerAsset.THEME):
        [result] = await audit_target(
            AuditTarget(asset, collection_id=9), context=make_context(Server())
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
        Server(asked=delete),
        copies=HeldImages(("0" * 64, "up")),
    )

    [result] = await audit_target(
        AuditTarget(ServerAsset.POSTER, collection_id=1), context=context
    )

    assert result.status is AuditStatus.SERVER_MISSING


async def test_a_finding_is_recorded_once_other_work_on_the_collection_ends(
    database: Database, make_context: MakeContext
) -> None:
    await _store_collection(database)
    context = make_context(Server(), copies=HeldImages(("0" * 64, "up")))

    [result] = await waits_for(
        context.local_assets.asset_storage.asset_locks,
        collection_lock(1),
        audit_target(AuditTarget(ServerAsset.POSTER, collection_id=1), context=context),
    )

    assert result.status is AuditStatus.SERVER_MISSING


async def test_a_collection_theme_that_cannot_be_compared_says_why(
    database: Database, make_context: MakeContext, app_config: Settings
) -> None:
    target = AuditTarget(ServerAsset.THEME, collection_id=1)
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
            id=1,
            server_item_id="box",
            title="Saga",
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
        AuditTarget(ServerAsset.THEME, collection_id=1), context=make_context(provider)
    )

    assert (result.status, result.reason) == (
        AuditStatus.THEME_UNKNOWN,
        "Could not download the media-server theme",
    )


async def test_a_collection_theme_file_that_cannot_be_read_is_an_error(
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
        AuditTarget(ServerAsset.THEME, collection_id=1), context=make_context(provider)
    )

    assert (result.status, result.reason) == (
        AuditStatus.ERROR,
        "The folder is locked",
    )


async def test_an_audit_compares_the_files_under_the_selected_folders(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    app_config: Settings,
    database: Database,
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
    monkeypatch.setattr(work, "CHUNK_SIZE", 1)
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
        read=note,
    )

    assert planned == [
        AuditTarget(ServerAsset.POSTER, 1),
        AuditTarget(ServerAsset.POSTER, 2),
        AuditTarget(ServerAsset.SEASON_POSTER, 2, 5),
    ]
    assert sum(read) == 3


async def test_a_collection_the_audit_fails_on_leaves_the_run_going(
    monkeypatch: pytest.MonkeyPatch,
    database: Database,
    make_context: MakeContext,
) -> None:
    await _store_collection(database)
    probe = JobProbe(JobKind.AUDIT, database)

    async def fail(*_args: object, **_kwargs: object) -> None:
        raise ConflictError("It is gone")

    monkeypatch.setattr(compare, "audit_collection_art", fail)

    await probe.run(
        compare.run_audit,
        AuditRequest(check_collections=True),
        audit_context=make_context(Server()),
        today=date(2026, 1, 1),
    )

    assert probe.terminal().status is LifecycleStatus.COMPLETED
    assert probe.terminal().log_targets == {"Error": 1}
    # The target shows among the results, not in the log alone.
    [failed] = await run_findings(probe.slot, database)
    assert (failed["title"], failed["reason"]) == ("Saga", "It is gone")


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
    await runtime.jobs[JobKind.AUDIT].wait_idle()

    assert runtime.jobs[JobKind.AUDIT].final is not None
