"""Shared Assets-run fixtures and controlled collaborators."""

lazy from dataclasses import dataclass, field
lazy from pathlib import Path
lazy from typing import Any, override

lazy import pytest
lazy from sqlmodel.ext.asyncio.session import AsyncSession

lazy from overture.config import Settings
lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.models.season import Season
lazy from overture.db.models.settings import AppSettings
lazy from overture.db.session import Database
lazy from overture.db.stored import stored_id
lazy from overture.domain import (
    ArtType,
    DownloadStatus,
    JobKind,
    JobOutcome,
    MediaType,
    ServerAsset,
)
lazy from overture.integrations.mediux import MediuxClient
lazy from overture.media_servers.registry import ProviderRegistry
lazy from overture.schemas.job_log import JobLogEntry
lazy from overture.services.art.candidates import ArtCandidates, CandidatePolicy
lazy from overture.services.art.collection_art import CollectionArtService
lazy from overture.services.art.matcher import ArtMatcher
lazy from overture.services.asset_runs import run as asset_run
lazy from overture.services.asset_runs.plan import AssetPlan, Slot, slot
lazy from overture.services.asset_runs.run import AssetRuns
lazy from overture.services.asset_runs.sources import BatchFacts
lazy from overture.services.catalog.index import CatalogIndex
lazy from overture.services.downloads.queue import (
    Download,
    DownloadQueue,
    JobTarget,
    QueuedJob,
)
lazy from overture.services.downloads.targets import Target
lazy from overture.services.downloads.youtube import YouTubeResolver
lazy from overture.services.image_workers import ImageWorkers
lazy from overture.services.local_assets.service import LocalAssets
lazy from overture.services.schedules.store import CATALOG_SCHEDULE, save_schedule
lazy from overture.services.servers.images import RemoteImages
lazy from overture.services.storage.assets import AssetStorage
lazy from overture.utils.audio import ThemeAudioMetadata
lazy from overture.utils.locks import KeyedLock
lazy from overture.utils.phash import PHASH_HEX_LENGTH
lazy from tests.helpers.factories import entry_of, seed_asset
lazy from tests.helpers.media_servers import served_item
lazy from tests.helpers.runtime_helpers import (
    JobProbe,
    NoopProviderRegistry,
    idle_downloads,
    make_local_assets,
    quiet_candidates,
    unused,
)


class Context(JobProbe):
    def __init__(self, database: Database, kind: JobKind = JobKind.ASSETS_ART) -> None:
        super().__init__(kind, database)

    @property
    @override
    def events(self) -> list[tuple[str, Any]]:
        return [
            (event.rsplit(".", 1)[1], payload)
            for event, payload in super().events
            if event.startswith(f"{self.slot.kind}.")
        ]


def progress_logs(context: Context) -> list[str]:
    """Return every progress entry the run published, in order, as lines."""
    return [
        JobLogEntry.model_validate(payload["log"]).format()
        for *_rest, payload in context.events
        if payload.get("log") is not None
    ]


def planned_event(context: Context) -> dict[str, Any]:
    """The event that fixed the run's total, after what planning read climbed to it.

    Every event after it carries the same total.
    """
    events = [payload for _, payload in context.events[1:]]
    index = next(
        i for i, payload in enumerate(events) if payload.get("total") is not None
    )
    planned = events[index]
    reads = [payload["read"] for payload in events[:index]]
    assert reads == sorted(reads)
    assert planned["read"] == planned["total"]
    assert {payload["total"] for payload in events[index:]} == {planned["total"]}
    return planned


def make_asset_runs(
    *,
    app_config: Settings,
    database: Database,
    provider_registry: ProviderRegistry | None = None,
    downloads: DownloadQueue | None = None,
    asset_locks: KeyedLock[int | str] | None = None,
    local_assets: LocalAssets | None = None,
    art_matcher: ArtMatcher | None = None,
    collection_art: CollectionArtService | None = None,
    mediux: MediuxClient | None = None,
    youtube_resolver: Any | None = None,
) -> AssetRuns:
    """Assets runs over a queue no worker runs, asking what a test hands in."""
    return AssetRuns(
        downloads=downloads or idle_downloads(),
        asset_locks=asset_locks or KeyedLock[int | str](),
        provider_registry=provider_registry or NoopProviderRegistry(),
        local_assets=local_assets
        or make_local_assets(app_config=app_config, database=database),
        art_matcher=art_matcher or unused(ArtMatcher),
        collection_art=collection_art or unused(CollectionArtService),
        candidates=quiet_candidates(
            app_config=app_config, database=database, mediux=mediux
        ),
        youtube_resolver=youtube_resolver or unused(YouTubeResolver),
        app_config=app_config,
        database=database,
    )


def record_downloads(monkeypatch: pytest.MonkeyPatch) -> list[JobTarget]:
    """Have a run's downloads end as they are queued, and return what they are for."""
    queue = idle_downloads()
    targets: list[JobTarget] = []

    async def record(target: Target, job: JobTarget, **_kwargs: object) -> QueuedJob:
        targets.append(job)
        download = Download(job, target.label, waited_on=False)
        queue.end(download, DownloadStatus.COMPLETED)
        return QueuedJob(download, created=True)

    monkeypatch.setattr(asset_run, "queue_download", record)
    return targets


def art_matcher(*, app_config: Settings, database: Database) -> ArtMatcher:
    asset_storage = AssetStorage(app_config=app_config)
    provider_registry = NoopProviderRegistry()
    return ArtMatcher(
        image_workers=ImageWorkers(app_config.IMAGE_WORKERS),
        local_assets=make_local_assets(
            app_config=app_config, database=database, asset_storage=asset_storage
        ),
        provider_registry=provider_registry,
        candidates=unused(ArtCandidates),
        images=unused(RemoteImages),
        database=database,
        compare_concurrency=2,
    )


def record_checked(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Return the IDs of the titles and collections a run records as checked."""
    checked: list[int] = []

    async def record(targets: list[Target], **_kwargs: object) -> None:
        checked.extend(
            stored_id(target.collection or target.title) for target in targets
        )

    monkeypatch.setattr(asset_run, "record_checks", record)
    return checked


@dataclass(frozen=True, slots=True)
class ArtRunWork:
    """One batch of art slots a test runs, and OvertureDB's entries for them."""

    targets: list[tuple[MediaItem, ArtType, Season | None]]
    public_index: CatalogIndex = field(default_factory=CatalogIndex.empty)


@dataclass(frozen=True, slots=True)
class ThemeRunWork:
    """One batch of titles whose themes a test runs."""

    items: list[MediaItem]
    search_format: str
    public_index: CatalogIndex = field(default_factory=CatalogIndex.empty)
    #: The shortest and longest theme a download takes, in seconds.
    durations: tuple[int, int] = (0, 3600)


def use_targets(
    monkeypatch: pytest.MonkeyPatch, targets: list[Target], facts: BatchFacts
) -> None:
    """Run an Assets job over *targets* as its only planned batch."""
    plan = AssetPlan()
    by_owner: dict[int, tuple[MediaItem, list[Any]]] = {}
    for target in targets:
        title = target.title
        assert title is not None
        by_owner.setdefault(title.id or 0, (title, []))[1].append(slot(target))
    for owner, slots in by_owner.values():
        plan.visit(owner, slots)

    async def planned(*_args: object, **_kwargs: object) -> AssetPlan:
        return plan

    async def loaded(
        *_args: object, **_kwargs: object
    ) -> tuple[list[Target], BatchFacts]:
        return targets, facts

    monkeypatch.setattr(asset_run, "plan_run", planned)
    monkeypatch.setattr("overture.services.asset_runs.run._Run._load", loaded)


def use_art_work(monkeypatch: pytest.MonkeyPatch, work: ArtRunWork) -> None:
    """Run the art runner over *work* as its only planned batch."""
    use_targets(
        monkeypatch,
        [
            Target(season, art_type.server_asset, item)
            if season is not None
            else Target(item, art_type.server_asset)
            for item, art_type, season in work.targets
        ],
        BatchFacts(work.public_index, CandidatePolicy.of(AppSettings())),
    )


def use_theme_work(monkeypatch: pytest.MonkeyPatch, work: ThemeRunWork) -> None:
    """Run the theme runner over *work* as its only planned batch."""
    use_targets(
        monkeypatch,
        [Target(item, ServerAsset.THEME) for item in work.items],
        BatchFacts(
            work.public_index,
            CandidatePolicy.of(AppSettings()),
            work.search_format,
            work.durations,
        ),
    )


async def enable_catalog(session: AsyncSession) -> None:
    """Switch OvertureDB on, as the user does with Enable OvertureDB."""
    await save_schedule(session, CATALOG_SCHEDULE, enabled=True)
    await session.commit()


async def disable_catalog(session: AsyncSession) -> None:
    """Switch OvertureDB off, which it is not unless the user says so."""
    await save_schedule(session, CATALOG_SCHEDULE, enabled=False)
    await session.commit()


def public_index(item_id: int, **fields: Any) -> CatalogIndex:
    """Build an index holding one catalog entry for *item_id*."""
    return CatalogIndex({item_id: entry_of(**fields)})


def movie_item(
    art: dict[str, dict[str, Any]] | None = None,
    **overrides: Any,
) -> MediaItem:
    """Build a detached movie MediaItem, optionally with artwork slots filled."""
    defaults: dict[str, Any] = {
        "id": 1,
        "title": "Movie",
        "media_type": MediaType.MOVIE,
        "folder_path": "/media/Movie",
        "last_matched_at": None,
    }
    defaults.update(overrides)
    item = served_item(**defaults)
    for art_type, fields in (art or {}).items():
        seed_asset(item, ArtType(art_type), **fields)
    return item


#: The bytes the fake catalog image has; a local file with them is identical.
CATALOG_BYTES = b"catalog artwork"


def fast_fingerprints(
    monkeypatch: pytest.MonkeyPatch, *, app_config: Settings
) -> ImageWorkers:
    """Fingerprint files without the decoding pool; the matrix never compares."""
    image_workers = ImageWorkers(app_config.IMAGE_WORKERS)

    async def fingerprint(_path: str) -> str:
        return "0" * PHASH_HEX_LENGTH

    monkeypatch.setattr(image_workers, "compute_from_file", fingerprint)
    return image_workers


async def no_tags(_path: Path) -> ThemeAudioMetadata:
    """Stand in for ffprobe on a file without embedded provenance."""
    return ThemeAudioMetadata(duration=30)


def write_existing_asset(
    storage: AssetStorage,
    folder: Path,
    asset: str,
    season: Season | None,
    *,
    identical: bool,
) -> None:
    if asset == "theme":
        (folder / "theme.mp3").write_bytes(b"existing theme")
        return
    path = Path(
        storage.resolve_art_paths(
            str(folder),
            ArtType(asset),
            season_folder_path=season.folder_path if season else None,
            season_num=1 if season else None,
        )[0]
    )
    path.parent.mkdir(exist_ok=True)
    path.write_bytes(CATALOG_BYTES if identical else b"existing artwork")


def visits(plan: AssetPlan) -> dict[int, tuple[Slot, ...]]:
    """Return every planned visit, keyed by owner ID."""
    return {
        owner_id: slots
        for batch in plan.batches()
        for owner_id, slots in batch.visits.items()
    }


def decided(plan: AssetPlan) -> dict[tuple[JobOutcome, str], int]:
    """Return what planning decided for titles, by outcome and reason."""
    return {
        (outcome, reason): count
        for (collection, outcome, reason), count in plan.decided.items()
        if not collection
    }
