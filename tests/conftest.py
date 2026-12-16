"""Shared backend test fixtures.

The suite sets required environment defaults before application imports so
tests never depend on a local .env, real media-server credentials, or /config.
"""

lazy import asyncio
lazy import errno
lazy import itertools
lazy import os
lazy import shutil
lazy import socket
lazy import traceback
lazy from collections import deque
lazy from concurrent.futures import ThreadPoolExecutor
lazy from contextlib import asynccontextmanager
lazy from contextvars import ContextVar
lazy from datetime import UTC, datetime
lazy from typing import Any, cast

os.environ.setdefault(
    "APP_PASSWORD_HASH",
    "$argon2id$v=19$m=19456,t=2,p=1$Y96qqNb5fWisYsjxPJH7rw$tmT2xh96T8fz3H2p6jD3VzxKyFZzHeUFucJGxjvSlM0",
)
os.environ.setdefault("MEDIA_SERVERS", "Plex")
os.environ.setdefault("MEDIA_SERVER_PLEX_TYPE", "plex")
os.environ.setdefault("MEDIA_SERVER_PLEX_URL", "http://127.0.0.1:32400")
os.environ.setdefault("MEDIA_SERVER_PLEX_API_KEY", "x" * 32)

lazy from collections.abc import AsyncGenerator, Callable, Generator
lazy from pathlib import Path

lazy import pytest
lazy from alembic import command
lazy from fastapi import FastAPI
lazy from fastapi.testclient import TestClient
lazy from httpx2 import ASGITransport, AsyncClient
lazy from hypothesis import settings
lazy from sqlalchemy import Connection
lazy from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    async_sessionmaker,
    create_async_engine,
)
lazy from sqlmodel.ext.asyncio.session import AsyncSession

lazy from overture.catalog_contract.contract import ART_HOSTS
lazy from overture.config import Settings
lazy from overture.db import metadata
lazy from overture.db.models.catalog import CatalogItem
lazy from overture.db.models.download_job import DownloadJob
lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.models.season import Season
lazy from overture.db.models.settings import AppSettings
lazy from overture.db.session import (
    Database,
    alembic_config,
    as_writer,
    configure_sqlite,
)
lazy from overture.domain import ArtType, MediaType, ServerType
lazy from overture.integrations.proxy import ProxyClientManager
lazy from overture.main import create_app
lazy from overture.runtime import build_runtime
lazy from overture.runtime_paths import database_path
lazy from overture.services.auth.credentials import CSRF_COOKIE, CSRF_HEADER
lazy from overture.services.auth.service import AuthService
lazy from overture.services.image_workers import ImageWorkers
lazy from overture.utils import image_fetch, rate_limit
lazy from overture.utils.locks import KeyedLock
lazy from overture.utils.rate_limit import RateLimitPause
lazy from tests.helpers.factories import (
    AppSettingsFactory,
    ArtSpec,
    CatalogItemFactory,
    DownloadJobFactory,
    MediaItemFactory,
    SeasonFactory,
    seed_asset,
)
lazy from tests.helpers.media_servers import (
    attach_servers,
    seed_test_server,
    served_item,
)
lazy from tests.helpers.pause_clock import PauseClock
lazy from tests.helpers.runtime_helpers import TEMP_IMAGE_CACHES
lazy from tests.helpers.workload import WRITING

#: Examples each fuzz test generates; the weekly run asks for many more.
settings.register_profile(
    "overture", max_examples=int(os.environ.get("FUZZ_EXAMPLES", "20")), deadline=None
)
settings.load_profile("overture")

READING: ContextVar[bool] = ContextVar("reading", default=False)


@pytest.fixture
def app_config() -> Settings:
    """Fresh validated configuration, independent of the process environment."""
    values = {name: field.default for name, field in Settings.model_fields.items()}
    values.update(
        {
            "APP_PASSWORD_HASH": (
                "$argon2id$v=19$m=19456,t=2,p=1$Y96qqNb5fWisYsjxPJH7rw$tmT2xh96T8fz3H2p6jD3VzxKyFZzHeUFucJGxjvSlM0"
            ),
            "MEDIA_SERVERS": "Plex",
            "MEDIA_SERVER_PLEX_TYPE": "plex",
            "MEDIA_SERVER_PLEX_URL": "http://127.0.0.1:32400",
            "MEDIA_SERVER_PLEX_API_KEY": "x" * 32,
        }
    )
    return Settings(**values)


@pytest.fixture(autouse=True)
def _terminate_image_worker_pools(
    request: pytest.FixtureRequest,
    monkeypatch: pytest.MonkeyPatch,
) -> Generator[None]:
    """Run image work in a thread pool by default and shut down every pool at teardown.

    Spawning a fresh Python interpreter per test dominates service tests that
    only need real Pillow decoding and hashing. Tests marked ``real_process_pool`` keep
    the production ``ProcessPoolExecutor`` to exercise process isolation.
    """
    real_pool = request.node.get_closest_marker("real_process_pool") is not None
    services: list[ImageWorkers] = []
    initialise = ImageWorkers.__init__

    def tracked(self: ImageWorkers, size: int, **kwargs: Any) -> None:
        if not real_pool and kwargs.get("executor") is None:
            kwargs["executor"] = ThreadPoolExecutor(max_workers=2)
        initialise(self, size, **kwargs)
        services.append(self)

    monkeypatch.setattr(ImageWorkers, "__init__", tracked)
    yield
    for service in services:
        service.shutdown()
    while TEMP_IMAGE_CACHES:
        shutil.rmtree(TEMP_IMAGE_CACHES.pop(), ignore_errors=True)


@pytest.fixture(autouse=True)
def _fresh_image_host_pauses(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep an image host one test rate-limits from pausing the next test."""
    monkeypatch.setattr(image_fetch, "IMAGE_HOST_PAUSES", RateLimitPause[str]())


@pytest.fixture
def pause_clock(monkeypatch: pytest.MonkeyPatch) -> PauseClock:
    """Run rate-limit pauses on a fake clock."""
    clock = PauseClock()
    monkeypatch.setattr(rate_limit, "monotonic", clock.monotonic)
    monkeypatch.setattr(rate_limit, "sleep", clock.sleep)
    return clock


@pytest.fixture(autouse=True)
def _sessions_stay_short(
    monkeypatch: pytest.MonkeyPatch,
) -> Generator[None]:
    """Fail any test whose code waits on something else while holding a connection.

    SQLite has one write lock, so a network call, blocking work, an asset lock
    or a wait for a bounded resource inside a write transaction stalls every
    other writer behind it; inside a read session it keeps a pooled connection
    from every other reader. The failures are collected, since the code under
    test may catch what it hits.
    """
    violations: list[str] = []
    write_session = Database.write_session
    read_session = Database.read_session

    @asynccontextmanager
    async def tracked_read(self: Database) -> AsyncGenerator[AsyncSession]:
        async with read_session(self) as session:
            token = READING.set(True)
            try:
                yield session
            finally:
                READING.reset(token)

    @asynccontextmanager
    async def tracked(self: Database) -> AsyncGenerator[AsyncSession]:
        async with write_session(self) as session:
            token = WRITING.set(True)
            try:
                yield session
            finally:
                WRITING.reset(token)

    def note(what: str) -> None:
        held = (
            "a write transaction"
            if WRITING.get()
            else "a read session"
            if READING.get()
            else None
        )
        if held is not None:
            frames = traceback.format_stack(limit=8)[:-2]
            violations.append(f"{what} in {held}:\n{''.join(frames)}")

    send = AsyncClient.send
    to_thread = asyncio.to_thread
    acquire: Callable[..., Any] = cast("Any", KeyedLock).acquire

    async def checked_send(self: AsyncClient, *args: Any, **kwargs: Any) -> Any:
        note("a network request")
        return await send(self, *args, **kwargs)

    def checked_to_thread(function: Any, /, *args: Any, **kwargs: Any) -> Any:
        note("blocking work")
        return to_thread(function, *args, **kwargs)

    def checked_acquire(self: KeyedLock[Any], key: Any) -> Any:
        note("an asset lock")
        return acquire(self, key)

    semaphore_acquire = asyncio.Semaphore.acquire

    async def checked_semaphore(self: asyncio.Semaphore) -> bool:
        if self.locked():
            note("waiting for a bounded resource")
        return await semaphore_acquire(self)

    monkeypatch.setattr(Database, "write_session", tracked)
    monkeypatch.setattr(Database, "read_session", tracked_read)
    monkeypatch.setattr(AsyncClient, "send", checked_send)
    monkeypatch.setattr(asyncio, "to_thread", checked_to_thread)
    monkeypatch.setattr(KeyedLock, "acquire", checked_acquire)
    monkeypatch.setattr(asyncio.Semaphore, "acquire", checked_semaphore)
    yield
    assert not violations, "\n".join(violations)


@pytest.fixture(autouse=True)
def _offline_dns(monkeypatch: pytest.MonkeyPatch) -> None:
    """Resolve host names without the network, the same way in every run.

    The catalog's art hosts and ``.test`` names are public, ``private.`` and
    ``internal.`` names are private, and anything else does not resolve.
    """

    def resolve(
        host: str | bytes | None, *_args: object, **_kwargs: object
    ) -> list[Any]:
        # The standard library passes a name as text, anyio as IDNA bytes.
        name = (host.decode() if isinstance(host, bytes) else host or "").lower()
        if name.startswith(("private.", "internal.")):
            address = "192.168.1.2"
        elif name in ART_HOSTS or name.endswith(".test"):
            address = "93.184.216.34"
        else:
            raise socket.gaierror(socket.EAI_NONAME, "Name or service not known")
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, 0))]

    monkeypatch.setattr(socket, "getaddrinfo", resolve)


@pytest.fixture(autouse=True)
def _offline_downloader(monkeypatch: pytest.MonkeyPatch) -> None:
    """Refuse to start yt-dlp, which reaches YouTube from a process of its own.

    A test of theme searches or downloads replaces the process it runs.
    """
    spawn = asyncio.create_subprocess_exec

    async def offline(program: str, *args: str, **kwargs: Any) -> Any:
        if "yt_dlp" in args:
            raise OSError(errno.ENETUNREACH, "Tests do not reach YouTube")
        return await spawn(program, *args, **kwargs)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", offline)


@pytest.fixture
def auth_service(app_config: Settings, database: Database) -> AuthService:
    return AuthService(app_config, database)


@pytest.fixture
async def session_token(auth_service: AuthService) -> str:
    """Issue a real persisted session shared by sync and async route tests."""
    return (await auth_service.new_session()).token.get_secret_value()


@pytest.fixture
def test_app(app_config: Settings, database: Database, tmp_path: Path) -> FastAPI:
    runtime = build_runtime(
        app_settings=app_config, database=database, config_dir=tmp_path
    )
    attach_servers(runtime.provider_registry, app_config)
    return create_app(runtime)


@pytest.fixture
def client(test_app: FastAPI) -> Generator[TestClient]:
    test_client = TestClient(test_app)
    try:
        yield test_client
    finally:
        test_client.close()


@pytest.fixture
async def async_client(test_app: FastAPI) -> AsyncGenerator[AsyncClient]:
    transport = ASGITransport(app=test_app)
    async with AsyncClient(transport=transport, base_url="http://test") as test_client:
        yield test_client


@pytest.fixture
def csrf_pair() -> tuple[str, str]:
    return CSRF_HEADER, "csrf-test-token"


@pytest.fixture
def authenticated_client(
    client: TestClient, csrf_pair: tuple[str, str], session_token: str
) -> TestClient:
    _header, token = csrf_pair
    client.cookies.set("overture_token", session_token)
    client.cookies.set(CSRF_COOKIE, token)
    return client


@pytest.fixture
def auth_headers(csrf_pair: tuple[str, str]) -> dict[str, str]:
    header, token = csrf_pair
    return {header: token}


@pytest.fixture
def media_root(tmp_path: Path) -> Path:
    root = tmp_path / "media"
    root.mkdir()
    return root


#: Library keys of both types that a sync of the test server once recorded,
#: so items and collections can be filed under them. None is listed; a test
#: that needs the server's current libraries records its provider's
#: sections, as a sync does.
TEST_LIBRARIES = (
    "1",
    "2",
    "3",
    "5",
    "9",
    "elsewhere",
    "extra",
    "jelly-movies",
    "jf-home-lib",
    "jf-movies-lib",
    "l1",
    "lib",
    "lib-1",
    "lib-shows",
    "lib1",
    "lib2",
    "library",
    "library-1",
    "m",
    "m2",
    "movies",
    "other",
    "plex-lib-1",
    "s",
    "shows",
    "tv",
    "x",
)


def _stamp_head(connection: Connection) -> None:
    config = alembic_config()
    config.attributes["connection"] = connection
    command.stamp(config, "head")


@pytest.fixture(scope="session")
def _seeded_database_template(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Build the seeded schema once per worker so each test copies it cleanly."""
    template = tmp_path_factory.mktemp("db-template") / "overture-template.db"

    async def build() -> None:
        engine = configure_sqlite(
            create_async_engine(
                f"sqlite+aiosqlite:///{template}",
                echo=False,
                connect_args={"check_same_thread": False},
            )
        )
        try:
            async with engine.begin() as conn:
                await conn.run_sync(metadata.create_all)
                # At the head revision, as the migrations leave it, so a
                # runtime that starts finds nothing to migrate.
                await conn.run_sync(_stamp_head)
                await seed_test_server(conn, TEST_LIBRARIES)
            # Flush WAL pages into the main file so copying it is self-contained.
            async with engine.connect() as conn:
                await conn.exec_driver_sql("PRAGMA journal_mode=DELETE")
        finally:
            await engine.dispose()

    asyncio.run(build())
    return template


@pytest.fixture
async def isolated_engine(
    tmp_path: Path,
    _seeded_database_template: Path,
) -> AsyncGenerator[AsyncEngine]:
    # Where the runtime the tests build keeps it, so backups find it.
    db_path = database_path(tmp_path)
    shutil.copyfile(_seeded_database_template, db_path)
    # Pooled like production: a fresh aiosqlite connection per session costs a
    # thread, the pragmas and a schema read, which dominates many tests.
    engine = configure_sqlite(
        create_async_engine(
            f"sqlite+aiosqlite:///{db_path}",
            echo=False,
            connect_args={"check_same_thread": False},
        )
    )

    try:
        yield engine
    finally:
        await engine.dispose()


@pytest.fixture
async def database(
    isolated_engine: AsyncEngine,
) -> Database:
    return Database("sqlite+aiosqlite://", engine=isolated_engine)


@pytest.fixture
def isolated_session_factory(
    isolated_engine: AsyncEngine,
) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(
        as_writer(isolated_engine), class_=AsyncSession, expire_on_commit=False
    )


@pytest.fixture
async def image_clients(
    app_config: Settings,
) -> AsyncGenerator[ProxyClientManager]:
    """Share and close the same bounded image-client pool production uses."""
    clients = ProxyClientManager(app_config=app_config)
    try:
        yield clients
    finally:
        await clients.close()


@pytest.fixture
async def db_session(
    isolated_engine: AsyncEngine,
) -> AsyncGenerator[AsyncSession]:
    async with AsyncSession(
        as_writer(isolated_engine), expire_on_commit=False
    ) as session:
        yield session


def _apply_art[OwnerT: MediaItem | Season](
    owner: OwnerT, art: ArtSpec | None
) -> OwnerT:
    """Populate artwork slots on a freshly built model.

    Artwork lives in ``media_item_art`` / ``season_art`` rather than in
    prefixed columns, so tests declare it as
    ``art={"poster": {"url": ..., "width": ...}}`` using the slot field names
    (``url``, ``file_hash``, ``phash``, ``width``, ``height``,
    ``file_mtime_ns``, ``file_size``); a ``file_hash`` records a local file.
    """
    for art_type, fields in (art or {}).items():
        seed_asset(owner, ArtType(art_type), **fields)
    return owner


#: Numbers the server items of titles a test builds without an ID.
_unsaved_items = itertools.count(1)


@pytest.fixture
def media_item_factory() -> MediaItemFactory:
    def factory(
        art: ArtSpec | None = None,
        **overrides: Any,
    ) -> MediaItem:
        values: dict[str, Any] = {
            "id": 1,
            "media_type": MediaType.MOVIE,
            "title": "Test Movie",
            "year": 2024,
            "folder_path": "/media/Test Movie",
            "library_id": "1:1",
        }
        values.update(overrides)
        # Each title is its own item on the test server.
        values.setdefault(
            "server_item_id",
            str(99 + values["id"]) if values["id"] else f"new-{next(_unsaved_items)}",
        )
        values["media_type"] = MediaType(values["media_type"])
        return _apply_art(served_item(**values), art)

    return factory


@pytest.fixture
def season_factory() -> SeasonFactory:
    def factory(
        art: ArtSpec | None = None,
        **overrides: Any,
    ) -> Season:
        values: dict[str, Any] = {
            "id": 10,
            "media_item_id": 1,
            "season_num": 1,
            "title": "Season 1",
        }
        values.update(overrides)
        return _apply_art(Season(**values), art)

    return factory


@pytest.fixture
def app_settings_factory() -> AppSettingsFactory:
    def factory(**overrides: Any) -> AppSettings:
        values: dict[str, Any] = {"id": 1}
        values.update(overrides)
        return AppSettings(**values)

    return factory


@pytest.fixture
def download_job_factory() -> DownloadJobFactory:
    def factory(**overrides: Any) -> DownloadJob:
        values: dict[str, Any] = {
            "media_item_id": 1,
            "job_type": "art",
            "target_url": "https://images.test/poster.jpg",
            "created_at": datetime(2026, 1, 1, tzinfo=UTC),
        }
        values.update(overrides)
        return DownloadJob(**values)

    return factory


@pytest.fixture
def catalog_item_factory() -> CatalogItemFactory:
    def factory(**overrides: Any) -> CatalogItem:
        values: dict[str, Any] = {
            "id": 1,
            "media_type": MediaType.MOVIE,
            "tmdb_id": 123,
            "title": "Catalog Movie",
            "poster_url": "https://images.test/poster.jpg",
        }
        values.update(overrides)
        values["media_type"] = MediaType(values["media_type"])
        return CatalogItem(**values)

    return factory


class FakeWebSocket:
    def __init__(self, incoming: list[dict[str, Any]] | None = None) -> None:
        self.accepted = False
        self.closed: tuple[int | None, str | None] | None = None
        self.sent: list[dict[str, Any]] = []
        self.sent_text: list[str] = []
        self._incoming = deque(incoming or [])

    async def accept(self) -> None:
        self.accepted = True

    async def close(self, code: int | None = None, reason: str | None = None) -> None:
        self.closed = (code, reason)

    async def send_json(self, payload: dict[str, Any]) -> None:
        self.sent.append(payload)

    async def send_text(self, payload: str) -> None:
        self.sent_text.append(payload)

    async def receive_json(self) -> dict[str, Any]:
        if self._incoming:
            return self._incoming.popleft()
        await asyncio.Future()
        return {}


class FakeMediaServerProvider:
    """A reachable Jellyfin server that holds nothing."""

    server_type = ServerType.JELLYFIN

    async def test_connection(self) -> bool:
        return True


@pytest.fixture
def fake_websocket_factory() -> type[FakeWebSocket]:
    return FakeWebSocket


@pytest.fixture
def fake_media_provider() -> FakeMediaServerProvider:
    return FakeMediaServerProvider()
