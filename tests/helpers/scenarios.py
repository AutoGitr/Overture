"""Workloads at a user's scale, which the capacity budgets and benchmarks share.

Each builder stores what its workload reads and returns the work to measure, so
a budget in CI and a benchmark run by hand time the same thing.
"""

lazy from collections.abc import Awaitable, Callable, Mapping
lazy from dataclasses import dataclass
lazy from itertools import batched
lazy from pathlib import Path
lazy from typing import Any, cast, override

lazy import pytest
lazy from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    async_sessionmaker,
    create_async_engine,
)
lazy from sqlmodel.ext.asyncio.session import AsyncSession

lazy from overture.catalog_contract.contract import SCHEMA_VERSION
lazy from overture.config import Settings
lazy from overture.db import metadata
lazy from overture.db.models.catalog import CatalogItem, CatalogItemSeason
lazy from overture.db.models.library import Library
lazy from overture.db.models.season import Season
lazy from overture.db.session import as_writer, configure_sqlite
lazy from overture.domain import (
    ArtType,
    CollectionOrder,
    FilterField,
    FilterOperator,
    MediaType,
    TermKind,
)
lazy from overture.media_servers.adapters import ServerItem
lazy from overture.repositories.collection_items import (
    CollectionItem,
    CollectionItemRepository,
)
lazy from overture.repositories.terms import TermRepository
lazy from overture.schemas.catalog import CatalogSyncStats
lazy from overture.schemas.criteria import FieldCondition, FilterGroup
lazy from overture.schemas.library import MediaItemSummary
lazy from overture.services.catalog import remote, staging
lazy from overture.services.collections.criteria import (
    CriteriaContext,
    criteria_terms,
    evaluate,
    order_items,
)
lazy from overture.services.items.library import list_library_summaries
lazy from overture.services.sync.reconciler import LibraryReconciler
lazy from overture.utils.time import utc_now
lazy from overture.utils.types import JsonValue
lazy from overture.ws.connection_manager import ClientConnection, ConnectionManager
lazy from tests.helpers.catalog_payloads import (
    catalog_jsonl,
    catalog_payload,
)
lazy from tests.helpers.factories import seed_asset
lazy from tests.helpers.media_servers import seed_test_server, served_item
lazy from tests.helpers.publishers import NullEventPublisher
lazy from tests.helpers.runtime_helpers import (
    NoopDownloads,
    database_for,
    make_local_assets,
)
lazy from tests.helpers.sync_helpers import RecordedReport, sync_full

#: A poster URL every catalog entry shares, so its host is resolved once.
SHARED_POSTER = "https://image.tmdb.org/t/p/original/poster.jpg"


@dataclass(frozen=True, slots=True)
class Scenario[T]:
    """A stored workload: *run* does the work measured, *close* releases it."""

    run: Callable[[], Awaitable[T]]
    close: Callable[[], Awaitable[None]]
    #: The database the work reads and writes, for a test to count what it stored.
    engine: AsyncEngine | None = None


async def database(path: Path) -> AsyncEngine:
    """A database at *path* holding the schema and the test media server."""
    engine = configure_sqlite(create_async_engine(f"sqlite+aiosqlite:///{path}"))
    async with engine.begin() as connection:
        await connection.run_sync(metadata.create_all)
        await seed_test_server(connection, [])
    return engine


def _sessions(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(
        as_writer(engine), class_=AsyncSession, expire_on_commit=False
    )


def served_movies(count: int) -> list[ServerItem]:
    """A movie library of *count* titles as a media server lists it."""
    return [
        ServerItem(
            id=f"movie-{index}",
            title=f"Movie {index:05d}",
            year=2000 + index % 25,
            guids={},
            media_type=MediaType.MOVIE,
            poster_url=None,
            background_url=None,
            library_id="1:movies",
        )
        for index in range(count)
    ]


async def library_sync(
    path: Path, app_config: Settings, count: int, *, synced: bool = False
) -> Scenario[RecordedReport]:
    """A full sync of *count* movies, into an empty library or one *synced* before."""
    engine = await database(path)
    database_ = database_for(_sessions(engine))
    reconciler = LibraryReconciler(
        publisher=NullEventPublisher(),
        local_assets=make_local_assets(app_config=app_config, database=database_),
        downloads=NoopDownloads(),
        app_config=app_config,
        database=database_,
    )
    items = served_movies(count)
    if synced:
        await sync_full(reconciler, items)

    async def run() -> RecordedReport:
        _, report = await sync_full(reconciler, items)
        return report

    return Scenario(run, engine.dispose, engine)


def catalog_entries(count: int) -> list[dict[str, Any]]:
    """*count* catalog entries, half movies and half shows with a season each."""
    return [
        {
            "media_type": MediaType.SHOW if index % 2 else MediaType.MOVIE,
            "title": f"Title {index:05d}",
            "year": 2000 + index % 25,
            "tmdb_id": index + 1 if index % 2 == 0 else None,
            "tvdb_id": index + 1 if index % 2 else None,
            "imdb_id": None,
            "poster_url": SHARED_POSTER,
            "background_url": None,
            "youtube_id_overturedb": None,
            "youtube_id_themerrdb": None,
            # Only shows have seasons.
            **(
                {"seasons": [{"season_num": 1, "poster_url": SHARED_POSTER}]}
                if index % 2
                else {}
            ),
        }
        for index in range(count)
    ]


async def catalog_import(
    path: Path,
    app_config: Settings,
    monkeypatch: pytest.MonkeyPatch,
    count: int,
) -> tuple[Scenario[None], list[str]]:
    """Importing a catalog of *count* entries, and each host it resolved."""
    resolved: list[str] = []

    async def public_url(url: str, **_kwargs: object) -> str:
        resolved.append(url)
        return url

    monkeypatch.setattr(remote, "public_art_url", public_url)
    engine = await database(path / "catalog.db")
    sessions = _sessions(engine)
    stats = CatalogSyncStats(entries=count, schema_version=SCHEMA_VERSION)
    payload = catalog_payload()
    payload["entries"] = catalog_entries(count)
    source = path / "catalog.jsonl"
    source.write_bytes(catalog_jsonl(payload))

    async def run() -> None:
        staged = path / "catalog.sqlite"
        staged.unlink(missing_ok=True)
        await staging.prepare(source, staged, app_config=app_config)
        async with sessions() as session:
            await staging.replace(session, staged, utc_now(), stats)
            await session.commit()

    return Scenario(run, engine.dispose, engine), resolved


class SnapshotSource:
    """A realtime snapshot naming *count* running downloads."""

    def __init__(self, count: int) -> None:
        self.count = count

    def capture(self) -> Mapping[str, Any]:
        return {}

    async def gather(self) -> Mapping[str, Any]:
        return {}

    def finish(
        self,
        captured: Mapping[str, Any],
        gathered: Mapping[str, Any],
        epoch: str,
        sequence: int,
    ) -> dict[str, JsonValue]:
        _ = captured, gathered
        return cast(
            "dict[str, JsonValue]",
            {
                "epoch": epoch,
                "sequence": sequence,
                "jobs": [
                    {
                        "event": "download.progress",
                        "data": {
                            "job": {"id": f"job-{index}", "status": "progress"},
                            "progress": index % 100,
                        },
                    }
                    for index in range(self.count)
                ],
            },
        )


class RecordingSocket(ClientConnection):
    """A browser connection that keeps the last message sent to it."""

    def __init__(self) -> None:
        self.message = ""

    @override
    async def accept(self) -> None:
        return None

    @override
    async def send_text(self, data: str, /) -> None:
        self.message = data

    @override
    async def close(self, code: int = 1000) -> None:
        return None

    @override
    async def send_json(self, data: Any, /) -> None:
        return None


async def realtime_snapshot(count: int) -> tuple[Scenario[None], RecordingSocket]:
    """Sending a snapshot of *count* downloads to one browser, and that browser."""
    manager = ConnectionManager()
    socket = RecordingSocket()
    await manager.connect(socket)
    source = SnapshotSource(count)

    async def run() -> None:
        await manager.send_realtime_snapshot(socket, source)

    return Scenario(run, manager.close), socket


async def _rule_library(sessions: async_sessionmaker[AsyncSession], count: int) -> None:
    """Store a library whose titles hold as many values as real ones do."""
    per_title = {
        TermKind.ACTOR: 55,
        TermKind.GENRE: 3,
        TermKind.TMDB_KEYWORD: 12,
        TermKind.WRITER: 3,
        TermKind.PRODUCER: 4,
    }
    async with sessions() as session:
        session.add(
            Library(
                id="1:rules", media_type=MediaType.MOVIE, server_id=1, title="Rules"
            )
        )
        await session.flush()
        session.add_all(
            served_item(
                id=item_id,
                media_type=MediaType.MOVIE,
                title=f"Title {item_id}",
                year=2000 + item_id % 25,
                server_item_id=f"server-{item_id}",
                library_id="1:rules",
            )
            for item_id in range(1, count + 1)
        )
        await session.flush()
        repo = TermRepository(session)
        for batch in batched(range(1, count + 1), 200, strict=False):
            await repo.assign_many(
                {
                    item_id: {
                        kind: [
                            f"{kind} {(item_id * 7 + place) % (count * 4)}"
                            for place in range(places)
                        ]
                        for kind, places in per_title.items()
                    }
                    for item_id in batch
                }
            )
        await session.commit()


async def rule_resolution(path: Path, count: int) -> Scenario[list[CollectionItem]]:
    """Resolving an actor rule over a library of *count* fully credited titles."""
    engine = await database(path)
    sessions = _sessions(engine)
    database_ = database_for(sessions)
    await _rule_library(sessions, count)
    criteria = FilterGroup(
        conditions=[
            FieldCondition(
                field=FilterField.ACTOR,
                operator=FilterOperator.IS,
                value=f"{TermKind.ACTOR} 21",
            )
        ]
    )
    context = CriteriaContext(sources={}, collections={}, now=utc_now())

    async def run() -> list[CollectionItem]:
        async with database_.read_session() as session:
            items = await CollectionItemRepository(session).library_items(
                MediaType.MOVIE, "1:rules", criteria_terms([criteria])
            )
        return order_items(
            evaluate(items, criteria, context), CollectionOrder.TITLE_ASC
        )

    return Scenario(run, engine.dispose, engine)


async def _listing_library(
    sessions: async_sessionmaker[AsyncSession], count: int
) -> None:
    """Store *count* titles, a quarter shows, each with a poster and catalog entry."""
    async with sessions() as session:
        session.add(
            Library(
                id="1:movies", media_type=MediaType.MOVIE, server_id=1, title="Movies"
            )
        )
        session.add(
            Library(id="1:shows", media_type=MediaType.SHOW, server_id=1, title="Shows")
        )
        await session.flush()
        items = [
            served_item(
                id=i,
                media_type=MediaType.SHOW if i % 4 == 0 else MediaType.MOVIE,
                title=f"Item {i:05d}",
                tmdb_id=i,
                tvdb_id=i if i % 4 == 0 else None,
                imdb_id=f"tt{i:07d}",
                folder_path=f"/media/{i}",
                server_item_id=f"s-{i}",
                library_id="1:shows" if i % 4 == 0 else "1:movies",
            )
            for i in range(1, count + 1)
        ]
        session.add_all(items)
        await session.flush()
        for item in items:
            seed_asset(
                item, ArtType.POSTER, file_hash="a" * 32, width=1000, height=1500
            )
        session.add_all(
            Season(media_item_id=i, season_num=1, episode_count=4)
            for i in range(1, count + 1)
            if i % 4 == 0
        )
        session.add_all(
            CatalogItem(
                id=i,
                media_type=MediaType.SHOW if i % 4 == 0 else MediaType.MOVIE,
                tmdb_id=i,
                tvdb_id=i if i % 4 == 0 else None,
                poster_url=f"https://image.tmdb.org/t/p/original/p{i}.jpg",
                background_url=f"https://image.tmdb.org/t/p/original/b{i}.jpg",
            )
            for i in range(1, count + 1)
        )
        session.add_all(
            CatalogItemSeason(
                catalog_item_id=i,
                season_num=1,
                poster_url=f"https://image.tmdb.org/t/p/original/s{i}.jpg",
            )
            for i in range(1, count + 1)
            if i % 4 == 0
        )
        await session.commit()


async def library_listing(path: Path, count: int) -> Scenario[list[MediaItemSummary]]:
    """Building the library list of *count* titles, as the sidebar loads it."""
    engine = await database(path)
    sessions = _sessions(engine)
    await _listing_library(sessions, count)

    async def run() -> list[MediaItemSummary]:
        async with sessions() as session:
            return await list_library_summaries(session)

    return Scenario(run, engine.dispose, engine)
