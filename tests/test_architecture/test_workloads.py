"""What each operation asks of the database, however large the library is."""

lazy import inspect
lazy from collections.abc import Awaitable, Callable
lazy from dataclasses import dataclass
lazy from pathlib import Path
lazy from typing import Any

lazy import pytest
lazy from pydantic import SecretStr
lazy from sqlalchemy.ext.asyncio import AsyncEngine

lazy from overture.config import Settings
lazy from overture.db.models.media_collection import (
    MediaCollection,
    MediaCollectionMember,
)
lazy from overture.db.session import Database
lazy from overture.domain import (
    CollectionOrder,
    FilterField,
    FilterOperator,
    MediaType,
    TermKind,
)
lazy from overture.integrations.proxy import ProxyClientManager
lazy from overture.jobs.registry import BackgroundJobRegistry
lazy from overture.media_servers.adapters import ServerItem
lazy from overture.repositories.libraries import LibraryRepository
lazy from overture.repositories.terms import TermRepository
lazy from overture.schemas.collection_presets import PresetExportRequest
lazy from overture.schemas.collections import (
    CollectionCreate,
    CollectionKindRequest,
    CollectionPreviewRequest,
)
lazy from overture.schemas.criteria import (
    FieldCondition,
    FilterGroup,
    SourceCondition,
    TmdbItemSource,
)
lazy from overture.schemas.library_filters import LibraryFilterMatchRequest
lazy from overture.schemas.removal import AssetRemoval, RemovalTarget
lazy from overture.schemas.renamer import (
    DeleteRequest,
    DeleteStatus,
    RenameItem,
    RenameRequest,
    RenameStatus,
)
lazy from overture.services.art.service import ArtService
lazy from overture.services.art.sets import ArtSets
lazy from overture.services.collections.service import CollectionsService
lazy from overture.services.needs import AssetNeeds
lazy from overture.services.removal import AssetRemover
lazy from overture.services.renamer.service import RenamerService
lazy from overture.services.sync.reconciler import LibraryReconciler
lazy from overture.utils.locks import KeyedLock
lazy from overture.utils.time import utc_now
lazy from tests.helpers.collection_fakes import (
    Art,
    FakeArrClient,
    FakeDownloads,
    FakePublisher,
    Lists,
    Provider,
    Tmdb,
    settings_row,
)
lazy from tests.helpers.collection_helpers import library_rule
lazy from tests.helpers.factories import JPEG
lazy from tests.helpers.media_servers import TEST_SERVER_ID, served_item
lazy from tests.helpers.mediux import FakeMediux, image, set_row, set_title
lazy from tests.helpers.publishers import NullEventPublisher
lazy from tests.helpers.runtime_helpers import (
    FINISHED,
    NoopDownloads,
    NoopProviderRegistry,
    job_event,
    make_local_assets,
    make_remover,
    scan_issue,
    unused,
)
lazy from tests.helpers.sync_helpers import sync_full
lazy from tests.helpers.workload import WRITING, Workload, recording, table_scans

#: Titles the small library holds; the operation runs again at twice as many.
_TITLES = 100
#: The tables a request must never read from end to end to answer for a few rows.
_LARGE_TABLES = ("media_items", "media_item_terms", "terms")

_LEAD = FilterGroup(
    conditions=[
        FieldCondition(
            field=FilterField.ACTOR, operator=FilterOperator.IS, value="Lead"
        )
    ]
)


@dataclass(slots=True)
class Bed:
    service: CollectionsService
    remover: AssetRemover
    renamer: RenamerService
    jobs: BackgroundJobRegistry
    database: Database
    engine: AsyncEngine
    #: The library folder every title's folder is in.
    media: Path
    regular: int
    smart: int
    next_id: int = 1

    async def stock(self, count: int) -> None:
        """Add titles holding many values, of which the first three star Lead."""
        first = self.next_id
        self.next_id += count
        async with self.database.write_session() as session:
            session.add_all(
                served_item(
                    id=item_id,
                    media_type=MediaType.MOVIE,
                    title=f"Title {item_id}",
                    year=2000,
                    tmdb_id=item_id,
                    server_item_id=f"server-{item_id}",
                    library_id="1:movies",
                    folder_path=str(self.media / f"Title {item_id}"),
                )
                for item_id in range(first, first + count)
            )
            await session.flush()
            await TermRepository(session).assign_many(
                {
                    item_id: {
                        TermKind.ACTOR: [
                            *(["Lead"] if item_id <= 3 else []),
                            *(f"Actor {item_id % 40 + n}" for n in range(12)),
                        ],
                        TermKind.GENRE: ["Drama", "Action"],
                        TermKind.LABEL: ["Kept"],
                    }
                    for item_id in range(first, first + count)
                }
            )


def _forbid_inside_writes(provider: Provider) -> None:
    """Make the fake server fail like the network guard fails a real request."""

    def guarded(name: str, call: Callable[..., Awaitable[object]]) -> Any:
        async def checked(*args: object, **kwargs: object) -> object:
            assert not WRITING.get(), f"{name} in a write transaction"
            return await call(*args, **kwargs)

        return checked

    for name, call in inspect.getmembers(provider, inspect.iscoroutinefunction):
        setattr(provider, name, guarded(name, call))


@pytest.fixture
def app_config(app_config: Settings) -> Settings:
    return app_config.model_copy(update={"TMDB_READ_ACCESS_TOKEN": SecretStr("tmdb")})


@pytest.fixture
async def bed(
    database: Database,
    isolated_engine: AsyncEngine,
    app_config: Settings,
    tmp_path: Path,
) -> Bed:
    provider = Provider(app_config)
    async with database.write_session() as session:
        await LibraryRepository(session).record(
            TEST_SERVER_ID, await provider.get_sections(), utc_now()
        )
        await session.merge(settings_row())
    remover = make_remover(provider, app_config=app_config, database=database)
    registry = NoopProviderRegistry(provider)
    service = CollectionsService(
        needs=AssetNeeds(database=database, provider_registry=registry),
        database=database,
        provider_registry=registry,
        publisher=FakePublisher(),
        downloads=FakeDownloads(),
        asset_locks=KeyedLock[int | str](),
        proxy_clients=unused(ProxyClientManager),
        app_config=app_config,
        tmdb=Tmdb(),
        mdblist=Lists(),
        remover=remover,
        art=Art(),
        radarr=FakeArrClient(1, "4k"),
        sonarr=FakeArrClient(2, "anime"),
    )
    _forbid_inside_writes(provider)
    jobs = BackgroundJobRegistry(NullEventPublisher())
    renamer = RenamerService(
        background_jobs=jobs,
        publisher=NullEventPublisher(),
        app_config=app_config,
        config_dir=tmp_path / "config",
        local_assets=make_local_assets(app_config=app_config, database=database),
        provider_registry=registry,
        database=database,
    )
    media = tmp_path / "media"
    media.mkdir()
    bench = Bed(service, remover, renamer, jobs, database, isolated_engine, media, 0, 0)
    await bench.stock(_TITLES)
    bench.regular = (
        await service.editor.create(
            CollectionCreate(
                collection_group="Films",
                title="Regular",
                rule=library_rule(criteria=_LEAD),
            )
        )
    ).id
    labelled = FilterGroup(
        conditions=[SourceCondition(source=TmdbItemSource(tmdb_ids=[1, 2]))]
    )
    bench.smart = (
        await service.editor.create(
            CollectionCreate(
                collection_group="Films",
                title="Smart",
                rule=library_rule(
                    criteria=labelled,
                    smart=True,
                    order_type=CollectionOrder.TITLE_ASC,
                ),
            )
        )
    ).id
    return bench


type Operation = Callable[[Bed], Awaitable[object]]


async def _preview(bed: Bed) -> object:
    return await bed.service.discovery.preview(
        CollectionPreviewRequest(rule=library_rule(criteria=_LEAD))
    )


async def _actors(bed: Bed) -> object:
    return await bed.service.discovery.field_values(
        MediaType.MOVIE, "1:movies", FilterField.ACTOR
    )


async def _recommend(bed: Bed) -> object:
    return await bed.service.discovery.recommend(
        CollectionKindRequest(rule=library_rule(criteria=_LEAD))
    )


async def _library_filter(bed: Bed) -> object:
    return await bed.service.library_filters.match(
        LibraryFilterMatchRequest(
            media_type=MediaType.MOVIE, conditions=_LEAD.conditions
        )
    )


async def _removal_options(bed: Bed) -> object:
    return await bed.remover.options(RemovalTarget(asset="art", item_ids=[1, 2, 3]))


async def _preset_export(bed: Bed) -> object:
    return await bed.service.presets.export(
        PresetExportRequest(collection_ids=[bed.regular, bed.smart])
    )


async def _preset_uses(bed: Bed) -> object:
    # Every tracked item is compared with OvertureDB's, which the network serves.
    return await bed.service.preset_uses.read_all()


async def _collection_set(bed: Bed) -> object:
    """Read what a Mediux Set holds for a collection and each of its movies."""
    async with bed.database.write_session() as session:
        row = await session.get_one(MediaCollection, bed.regular)
        row.tmdb_collection_id = 10
        row.last_synced_at = utc_now()
        for number in (1, 2, 3):
            await session.merge(
                MediaCollectionMember(
                    collection_id=bed.regular, media_item_id=number, position=number
                )
            )
    movies = [set_title(number, poster=image(number)) for number in (1, 2, 3)]
    mediux = FakeMediux(
        {
            "/collections/tmdb/10": "/collections/10",
            "/collection-set/1": set_row(1, collection=set_title(10, movies=movies)),
            **{f"/movies/tmdb/{number}": f"/movies/{number}" for number in (1, 2, 3)},
        }
    )
    sets = ArtSets(database=bed.database, mediux=mediux.client, art=unused(ArtService))
    held = await sets.of_collection(bed.regular, 1)
    assert len(held.pieces) == 3
    return held


def _misnamed(bed: Bed) -> list[tuple[Path, Path]]:
    """Put a misnamed poster in three titles' folders, as a Renamer scan lists them.

    Returns:
        Each file and the name the scan suggests for it.
    """
    found: list[tuple[Path, Path]] = []
    for item_id in (1, 2, 3):
        folder = bed.media / f"Title {item_id}"
        folder.mkdir(exist_ok=True)
        (folder / "poster.jpg").unlink(missing_ok=True)
        (folder / "cover.jpg").write_bytes(JPEG)
        found.append((folder / "cover.jpg", folder / "poster.jpg"))
    bed.jobs.renamer.save_snapshot(
        "renamer.completed",
        job_event(
            "renamer.completed",
            {
                "finished_at": FINISHED,
                "issues": [scan_issue(str(file), str(name)) for file, name in found],
            },
        ),
    )
    return found


async def _renamer_rename(bed: Bed) -> None:
    renames = [
        RenameItem(current_path=str(file), suggested_path=str(name))
        for file, name in _misnamed(bed)
    ]
    response = await bed.renamer.rename_assets(
        RenameRequest(renames=renames, snapshot_finished_at=FINISHED)
    )
    assert {result.status for result in response.results} == {RenameStatus.RENAMED}


async def _renamer_delete(bed: Bed) -> None:
    paths = [str(file) for file, _ in _misnamed(bed)]
    response = await bed.renamer.delete_assets(
        DeleteRequest(paths=paths, snapshot_finished_at=FINISHED)
    )
    assert {result.status for result in response.results} == {DeleteStatus.DELETED}


#: Each operation, and how many statements it may take at any library size.
OPERATIONS: dict[str, tuple[Operation, int]] = {
    # A rule sync reads its libraries' names once, for its log lines.
    "regular rule sync": (lambda bed: bed.service.rules.sync(bed.regular), 41),
    "smart rule sync": (lambda bed: bed.service.rules.sync(bed.smart), 40),
    "preview": (_preview, 10),
    "field values": (_actors, 3),
    "recommendation": (_recommend, 5),
    "library filter": (_library_filter, 10),
    "collection detail": (lambda bed: bed.service.reader.get(bed.regular), 15),
    "collection list": (lambda bed: bed.service.reader.listed(), 15),
    "removal options": (_removal_options, 6),
    "preset export": (_preset_export, 17),
    "preset uses": (_preset_uses, 1),
    "collection theme removal": (
        lambda bed: bed.service.themes.remove(bed.regular, AssetRemoval()),
        12,
    ),
    # Storing its members is five of them.
    "collection Set": (_collection_set, 16),
    "renamer rename": (_renamer_rename, 24),
    "renamer delete": (_renamer_delete, 5),
}

#: Operations that load titles, and how many rows of them each loads. One on
#: files loads the titles holding them, read again to refresh and announce
#: them; a Set loads its collection's movies.
_TITLE_ROWS = {"renamer rename": 12, "renamer delete": 6, "collection Set": 3}


async def _measure(bed: Bed, operation: Operation) -> Workload:
    with recording(bed.engine) as workload:
        await operation(bed)
    return workload


@pytest.mark.parametrize("name", OPERATIONS)
async def test_cost_does_not_grow_with_the_library(bed: Bed, name: str) -> None:
    operation, statements = OPERATIONS[name]
    # The first run settles what a sync only does once.
    await operation(bed)

    small = await _measure(bed, operation)
    await bed.stock(_TITLES)
    large = await _measure(bed, operation)

    assert large.counts == small.counts
    assert len(large.statements) <= statements, large.statements
    assert large.entities["MediaItem"] <= _TITLE_ROWS.get(name, 0), large.entities


@pytest.mark.parametrize("name", OPERATIONS)
async def test_no_operation_reads_a_large_table_end_to_end(bed: Bed, name: str) -> None:
    workload = await _measure(bed, OPERATIONS[name][0])

    assert not await table_scans(bed.engine, workload.selects, _LARGE_TABLES)


def _listing(count: int) -> list[ServerItem]:
    return [
        ServerItem(
            id=f"server-{index}",
            title=f"Title {index}",
            year=2000,
            guids={"tmdb": str(index)},
            media_type=MediaType.MOVIE,
            poster_url=None,
            background_url=None,
            library_id="1:movies",
            credits={
                TermKind.ACTOR: tuple(f"Actor {index % 40 + n}" for n in range(30))
            },
            genres=("Drama", "Action"),
        )
        for index in range(1, count + 1)
    ]


async def test_resyncing_an_unchanged_title_costs_the_same_at_any_size(
    database: Database, isolated_engine: AsyncEngine, app_config: Settings
) -> None:
    reconciler = LibraryReconciler(
        publisher=NullEventPublisher(),
        local_assets=make_local_assets(app_config=app_config, database=database),
        downloads=NoopDownloads(),
        app_config=app_config,
        database=database,
    )
    small, large = _listing(50), _listing(100)
    await sync_full(reconciler, large)

    with recording(isolated_engine) as few:
        await sync_full(reconciler, small, library_ids=["1:other"])
    with recording(isolated_engine) as many:
        await sync_full(reconciler, large)

    # One statement in either direction: batches round differently.
    per_title = len(few.statements) / len(small)
    assert len(many.statements) <= per_title * len(large) + 10
    assert many.entities["MediaItem"] <= 2 * len(large) + few.entities["MediaItem"]
    assert per_title <= 12, per_title
    assert many.largest_write <= few.largest_write + 1
