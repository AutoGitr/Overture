"""Asset rename validation, filesystem outcomes, and snapshot updates."""

lazy import asyncio
lazy import errno
lazy from collections.abc import Callable, Collection
lazy from functools import partial
lazy from pathlib import Path
lazy from typing import Any

lazy import pytest
lazy from sqlmodel.ext.asyncio.session import AsyncSession

lazy from overture.config import Settings
lazy from overture.db.session import Database
lazy from overture.domain import (
    JobKind,
    LifecycleStatus,
    MediaType,
    ServerAsset,
    ServerType,
)
lazy from overture.jobs.registry import Jobs
lazy from overture.schemas.common import Status
lazy from overture.schemas.renamer import (
    ScanRequest,
)
lazy from overture.services.local_assets.service import LocalAssets
lazy from overture.services.renamer import service
lazy from overture.services.renamer.service import RenamerService
lazy from overture.services.storage.assets import AssetStorage
lazy from overture.utils.errors import ConflictError
lazy from overture.utils.time import utc_now
lazy from tests.helpers.factories import JPEG, MP3, png_header
lazy from tests.helpers.media_servers import configure, served_item
lazy from tests.helpers.publishers import NullEventPublisher
lazy from tests.helpers.runtime_helpers import (
    NoopProviderRegistry,
    RecordingPublisher,
    finish_run,
    make_local_assets,
    run_findings,
    scan_issue,
)
lazy from tests.helpers.waits import HANG_GUARD


def _asset_service(
    jobs: Jobs,
    publisher: NullEventPublisher,
    *,
    app_config: Settings,
    database: Database,
    local_assets: LocalAssets | None = None,
    provider: object | None = None,
) -> RenamerService:
    return RenamerService(
        jobs=jobs,
        publisher=publisher,
        app_config=app_config,
        local_assets=local_assets
        or make_local_assets(
            app_config=app_config,
            database=database,
            asset_storage=AssetStorage(app_config=app_config),
        ),
        provider_registry=NoopProviderRegistry(provider),
        database=database,
    )


def _status(issue: dict[str, Any]) -> str | None:
    """What became of a scan's issue: a word, or why nothing did."""
    done = next(
        (word for word in ("renamed", "deleted", "conflict") if issue[word]), None
    )
    return done or issue["rename_error"]


async def _rename(
    asset_service: RenamerService,
    jobs: Jobs,
    database: Database,
    *renames: tuple[Path, Path],
) -> list[str | None]:
    """Rename files the last scan suggested, returning what became of each."""
    scan = jobs[JobKind.RENAMER]
    issues = (scan_issue(str(current), str(name)) for current, name in renames)
    await asset_service.rename_assets(await finish_run(scan, database, *issues))
    return [_status(issue) for issue in await run_findings(scan, database)]


def _names(folder: Path) -> list[str]:
    """Return the names in *folder* as the filesystem spells them."""
    return sorted(path.name for path in folder.iterdir())


class RefreshingProvider:
    def __init__(self) -> None:
        self.refreshed: list[tuple[str, list[str]]] = []

    async def refresh_item(
        self, item_id: str, *, unlock: Collection[ServerAsset]
    ) -> None:
        self.refreshed.append((item_id, sorted(unlock)))


@pytest.fixture
def make_service(
    app_config: Settings, database: Database
) -> Callable[..., RenamerService]:
    return partial(_asset_service, app_config=app_config, database=database)


async def test_rename_batch_preserves_conflicts_and_records_success(
    make_service: Callable[..., RenamerService],
    tmp_path: Path,
    database: Database,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def roots(_session: AsyncSession) -> list[Path]:
        return [tmp_path]

    monkeypatch.setattr(service, "require_trusted_media_roots", roots)
    source = tmp_path / "cover.jpg"
    target = tmp_path / "poster.jpg"
    source.write_bytes(JPEG + b"poster")
    conflict = tmp_path / "fanart.jpg"
    conflict.write_bytes(JPEG + b"replacement")
    background = tmp_path / "background.jpg"
    background.write_bytes(JPEG + b"existing")
    publisher = NullEventPublisher()
    jobs = Jobs(publisher, database=database)
    asset_service = make_service(jobs, publisher)

    statuses = await _rename(
        asset_service, jobs, database, (source, target), (conflict, background)
    )

    assert statuses == ["renamed", "conflict"]
    assert target.read_bytes() == JPEG + b"poster"
    assert not source.exists()
    assert conflict.read_bytes() == JPEG + b"replacement"
    assert background.read_bytes() == JPEG + b"existing"


@pytest.mark.parametrize(
    ("current_name", "suggested_name", "reason"),
    [
        ("../outside.jpg", "poster.jpg", "Unauthorized current path"),
        ("cover.jpg", "../poster.jpg", "between folders"),
        ("cover.jpg", "movie.mkv", "Not an image or theme file name"),
        ("cover.jpg", "nested/poster.jpg", "between folders"),
        ("movie.mkv", "poster.jpg", "Not an image or MP3"),
        ("missing.jpg", "poster.jpg", "Source not found"),
    ],
)
async def test_invalid_renames_leave_files_untouched(
    make_service: Callable[..., RenamerService],
    tmp_path: Path,
    database: Database,
    monkeypatch: pytest.MonkeyPatch,
    current_name: str,
    suggested_name: str,
    reason: str,
) -> None:
    async def roots(_session: AsyncSession) -> list[Path]:
        return [tmp_path]

    monkeypatch.setattr(service, "require_trusted_media_roots", roots)
    (tmp_path / "nested").mkdir()
    source = tmp_path / "cover.jpg"
    source.write_bytes(JPEG + b"original")
    (tmp_path / "movie.mkv").write_bytes(b"media")
    publisher = NullEventPublisher()
    jobs = Jobs(publisher, database=database)
    asset_service = make_service(jobs, publisher)
    [status] = await _rename(
        asset_service,
        jobs,
        database,
        (tmp_path / current_name, tmp_path / suggested_name),
    )
    assert reason in (status or "")
    assert source.read_bytes() == JPEG + b"original"
    assert not (tmp_path / "poster.jpg").exists()


async def test_rename_reports_filesystem_failure_without_changing_source(
    make_service: Callable[..., RenamerService],
    tmp_path: Path,
    database: Database,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def roots(_session: AsyncSession) -> list[Path]:
        return [tmp_path]

    def fail(*_args: object, **_kwargs: object) -> None:
        raise OSError(errno.EIO, "filesystem unavailable")

    source = tmp_path / "cover.jpg"
    source.write_bytes(JPEG + b"original")
    monkeypatch.setattr(service, "require_trusted_media_roots", roots)
    monkeypatch.setattr(type(source), "rename", fail)
    publisher = NullEventPublisher()
    jobs = Jobs(publisher, database=database)
    asset_service = make_service(jobs, publisher)
    [status] = await _rename(
        asset_service, jobs, database, (source, tmp_path / "poster.jpg")
    )
    assert "filesystem unavailable" in (status or "")
    assert source.read_bytes() == JPEG + b"original"
    assert not (tmp_path / "poster.jpg").exists()


@pytest.mark.parametrize("symlink_source", [True, False])
async def test_rename_does_not_follow_source_or_destination_symlinks(
    make_service: Callable[..., RenamerService],
    tmp_path: Path,
    database: Database,
    monkeypatch: pytest.MonkeyPatch,
    symlink_source: bool,
) -> None:
    async def roots(_session: AsyncSession) -> list[Path]:
        return [tmp_path]

    monkeypatch.setattr(service, "require_trusted_media_roots", roots)
    original = tmp_path / "original.jpg"
    original.write_bytes(JPEG + b"original")
    source = tmp_path / "cover.jpg"
    target = tmp_path / "poster.jpg"
    try:
        if symlink_source:
            source.symlink_to(original)
        else:
            source.write_bytes(JPEG + b"source")
            target.symlink_to(tmp_path / "missing.jpg")
    except OSError:
        pytest.skip("Filesystem does not allow symlink creation")

    publisher = NullEventPublisher()
    jobs = Jobs(publisher, database=database)
    asset_service = make_service(jobs, publisher)
    [status] = await _rename(asset_service, jobs, database, (source, target))

    assert (status == "conflict") is not symlink_source
    assert original.read_bytes() == JPEG + b"original"
    assert source.read_bytes() == (
        JPEG + b"original" if symlink_source else JPEG + b"source"
    )
    if not symlink_source:
        assert target.is_symlink()


async def test_a_rename_waits_for_work_on_the_same_title(
    make_service: Callable[..., RenamerService],
    tmp_path: Path,
    database: Database,
    monkeypatch: pytest.MonkeyPatch,
    app_config: Settings,
) -> None:
    async def roots(_session: AsyncSession) -> list[Path]:
        return [tmp_path]

    monkeypatch.setattr(service, "require_trusted_media_roots", roots)
    folder = tmp_path / "Movie"
    folder.mkdir()
    (folder / "cover.jpg").write_bytes(JPEG)
    async with database.write_session() as session:
        session.add(
            served_item(
                id=7,
                media_type=MediaType.MOVIE,
                title="Movie",
                folder_path=str(folder),
            )
        )
    local_assets = make_local_assets(app_config=app_config, database=database)
    jobs = Jobs(NullEventPublisher(), database=database)
    asset_service = make_service(jobs, NullEventPublisher(), local_assets=local_assets)

    async with local_assets.asset_storage.asset_locks.acquire(7):
        renaming = asyncio.create_task(
            _rename(
                asset_service,
                jobs,
                database,
                (folder / "cover.jpg", folder / "poster.jpg"),
            )
        )
        await asyncio.sleep(0.2)
        assert _names(folder) == ["cover.jpg"]

    assert await renaming == ["renamed"]
    assert _names(folder) == ["poster.jpg"]


async def test_a_case_only_rename_succeeds_on_any_filesystem(
    make_service: Callable[..., RenamerService],
    tmp_path: Path,
    database: Database,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def roots(_session: AsyncSession) -> list[Path]:
        return [tmp_path]

    monkeypatch.setattr(service, "require_trusted_media_roots", roots)
    movie = tmp_path / "Movie"
    movie.mkdir()
    (movie / "Poster.jpg").write_bytes(JPEG + b"poster")
    (movie / "Theme.MP3").write_bytes(MP3 + b"theme")
    jobs = Jobs(NullEventPublisher(), database=database)
    asset_service = make_service(jobs, NullEventPublisher())

    statuses = await _rename(
        asset_service,
        jobs,
        database,
        (movie / "Poster.jpg", movie / "poster.jpg"),
        (movie / "Theme.MP3", movie / "theme.mp3"),
    )

    assert statuses == ["renamed", "renamed"]
    assert _names(movie) == ["poster.jpg", "theme.mp3"]


async def test_a_rename_never_leaves_a_slot_in_two_image_formats(
    make_service: Callable[..., RenamerService],
    tmp_path: Path,
    database: Database,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def roots(_session: AsyncSession) -> list[Path]:
        return [tmp_path]

    monkeypatch.setattr(service, "require_trusted_media_roots", roots)
    (tmp_path / "cover.jpg").write_bytes(JPEG + b"cover")
    (tmp_path / "poster.png").write_bytes(JPEG + b"existing")
    jobs = Jobs(NullEventPublisher(), database=database)
    asset_service = make_service(jobs, NullEventPublisher())

    statuses = await _rename(
        asset_service, jobs, database, (tmp_path / "cover.jpg", tmp_path / "poster.jpg")
    )

    assert statuses == ["conflict"]
    assert (tmp_path / "cover.jpg").read_bytes() == JPEG + b"cover"
    assert not (tmp_path / "poster.jpg").exists()


async def test_renames_refresh_the_owning_item_and_its_server_copy(
    make_service: Callable[..., RenamerService],
    tmp_path: Path,
    database: Database,
    monkeypatch: pytest.MonkeyPatch,
    *,
    app_config: Settings,
) -> None:
    async def roots(_session: AsyncSession) -> list[Path]:
        return [tmp_path]

    monkeypatch.setattr(service, "require_trusted_media_roots", roots)
    show = tmp_path / "Show"
    season = show / "Season 01"
    season.mkdir(parents=True)
    (show / "cover.jpg").write_bytes(JPEG + b"poster")
    (season / "folder.jpg").write_bytes(JPEG + b"season poster")
    async with database.write_session() as session:
        session.add(
            served_item(
                id=7,
                media_type=MediaType.SHOW,
                title="Show",
                folder_path=str(show),
                server_item_id="plex-7",
            )
        )
    local_assets = make_local_assets(app_config=app_config, database=database)
    reconciled: list[dict[str, Any]] = []

    async def reconcile(**kwargs: Any) -> None:
        reconciled.append(kwargs)

    monkeypatch.setattr(local_assets, "reconcile", reconcile)
    provider = RefreshingProvider()
    jobs = Jobs(NullEventPublisher(), database=database)
    asset_service = make_service(
        jobs, NullEventPublisher(), local_assets=local_assets, provider=provider
    )

    statuses = await _rename(
        asset_service,
        jobs,
        database,
        (show / "cover.jpg", show / "poster.jpg"),
        (season / "folder.jpg", season / "Season01.jpg"),
    )

    assert statuses == ["renamed", "renamed"]
    # The season folder's rename refreshes the show's records too.
    assert reconciled == [{"item_ids": {7}}]
    # The show poster is unlocked; the season poster is not the show's.
    assert provider.refreshed == [("plex-7", ["poster"])]


async def _delete(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *paths: Path,
    app_config: Settings,
    database: Database,
) -> list[str | None]:
    """Delete files the last scan listed, returning what became of each."""

    async def roots(_session: AsyncSession) -> list[Path]:
        return [tmp_path / "media"]

    monkeypatch.setattr(service, "require_trusted_media_roots", roots)
    publisher = NullEventPublisher()
    jobs = Jobs(publisher, database=database)
    scan = jobs[JobKind.RENAMER]
    chosen = await finish_run(
        scan,
        database,
        *(scan_issue(str(path), str(path.with_name("poster.jpg"))) for path in paths),
    )
    asset_service = _asset_service(
        jobs, publisher, app_config=app_config, database=database
    )
    await asset_service.delete_assets(chosen)
    return [_status(issue) for issue in await run_findings(scan, database)]


async def test_delete_removes_listed_images_and_records_it_in_the_scan(
    tmp_path: Path,
    database: Database,
    monkeypatch: pytest.MonkeyPatch,
    *,
    app_config: Settings,
) -> None:
    folder = tmp_path / "media" / "Movie"
    folder.mkdir(parents=True)
    extra = folder / "folder.jpg"
    extra.write_bytes(JPEG + b"extra poster")
    poster = folder / "poster.jpg"
    poster.write_bytes(JPEG + b"poster")
    notes = folder / "fanart.jpg"
    notes.write_bytes(b"not an image")

    outcomes = await _delete(
        tmp_path,
        monkeypatch,
        extra,
        poster,
        notes,
        app_config=app_config,
        database=database,
    )

    assert outcomes[:2] == [
        "deleted",
        "Overture reads this file; it is not deleted here",
    ]
    assert "Not an image or MP3" in (outcomes[2] or "")
    assert not extra.exists()
    assert poster.exists()
    assert notes.exists()


async def test_delete_refuses_files_the_last_scan_did_not_list(
    make_service: Callable[..., RenamerService], tmp_path: Path, database: Database
) -> None:
    folder = tmp_path / "media"
    folder.mkdir()
    other = folder / "cover.jpg"
    other.write_bytes(JPEG + b"cover")
    publisher = NullEventPublisher()
    jobs = Jobs(publisher, database=database)
    chosen = await finish_run(jobs[JobKind.RENAMER], database)
    asset_service = make_service(jobs, publisher)

    with pytest.raises(ConflictError):
        await asset_service.delete_assets(chosen)
    assert other.exists()


async def test_delete_says_which_files_it_could_not_remove(
    tmp_path: Path,
    database: Database,
    monkeypatch: pytest.MonkeyPatch,
    *,
    app_config: Settings,
) -> None:
    (tmp_path / "media").mkdir()

    outcomes = await _delete(
        tmp_path,
        monkeypatch,
        tmp_path / "media" / "gone.jpg",
        tmp_path / "elsewhere" / "cover.jpg",
        app_config=app_config,
        database=database,
    )

    assert outcomes == ["Source not found", "Unauthorized current path"]


async def test_a_server_that_dropped_the_title_is_not_asked_to_reload_it(
    make_service: Callable[..., RenamerService],
    tmp_path: Path,
    database: Database,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A season poster renamed in the show's folder unlocks no art of the show."""

    async def roots(_session: AsyncSession) -> list[Path]:
        return [tmp_path]

    monkeypatch.setattr(service, "require_trusted_media_roots", roots)
    folders = {name: tmp_path / name for name in ("Held", "Dropped")}
    for folder in folders.values():
        folder.mkdir()
        (folder / "one.jpg").write_bytes(JPEG + b"one")
    async with database.write_session() as session:
        for number, (name, folder) in enumerate(folders.items(), start=1):
            item = served_item(
                id=number,
                media_type=MediaType.SHOW,
                title=name,
                folder_path=str(folder),
                server_item_id=name,
            )
            if name == "Dropped":
                item.copies[0].removed_at = utc_now()
            session.add(item)
    provider = RefreshingProvider()
    jobs = Jobs(NullEventPublisher(), database=database)
    asset_service = make_service(jobs, NullEventPublisher(), provider=provider)

    statuses = await _rename(
        asset_service,
        jobs,
        database,
        *((folder / "one.jpg", folder / "Season01.jpg") for folder in folders.values()),
    )

    assert statuses == ["renamed", "renamed"]
    assert provider.refreshed == [("Held", [])]


@pytest.mark.parametrize("chosen", [True, False], ids=["titles", "roots"])
async def test_a_scan_runs_in_the_background_over_what_was_chosen(
    make_service: Callable[..., RenamerService],
    tmp_path: Path,
    database: Database,
    app_config: Settings,
    monkeypatch: pytest.MonkeyPatch,
    *,
    chosen: bool,
) -> None:
    configure(app_config, type=ServerType.PLEX)
    movie, show = tmp_path / "movies" / "Movie", tmp_path / "shows" / "Show"
    async with database.write_session() as session:
        for number, (folder, media_type) in enumerate(
            ((movie, MediaType.MOVIE), (show, MediaType.SHOW)), start=1
        ):
            (folder / "Season 01").mkdir(parents=True)
            (folder / "Season 01" / "cover.png").write_bytes(png_header(1000, 1500))
            (folder / "wide.png").write_bytes(png_header(1920, 1080))
            session.add(
                served_item(
                    id=number,
                    media_type=media_type,
                    title=folder.name,
                    folder_path=str(folder),
                )
            )
    local_assets = make_local_assets(app_config=app_config, database=database)
    refreshed: list[dict[str, Any]] = []

    async def reconcile(*, read: object, **scope: Any) -> None:
        assert callable(read)
        refreshed.append(scope)

    monkeypatch.setattr(local_assets, "reconcile", reconcile)
    publisher = RecordingPublisher()
    jobs = Jobs(publisher, database=database)
    asset_service = make_service(jobs, publisher, local_assets=local_assets)
    roots = [str(movie.parent)], [str(show.parent)]

    started = await asset_service.start_scan(
        ScanRequest(item_ids=[1, 2], art_types=[ServerAsset.SEASON_POSTER])
        if chosen
        else ScanRequest(
            movie_folders=roots[0],
            show_folders=roots[1],
            art_types=[ServerAsset.SEASON_POSTER],
        )
    )

    async def finished() -> bool:
        return jobs[JobKind.RENAMER].final is not None

    await asyncio.wait_for(publisher.wait_until(finished), HANG_GUARD)
    assert started.status is Status.STARTED
    snapshot = jobs[JobKind.RENAMER].final
    assert snapshot is not None
    assert snapshot.status is LifecycleStatus.COMPLETED
    # Only a show has seasons, and only what was asked for is looked for.
    [found] = await run_findings(jobs[JobKind.RENAMER], database)
    assert found["suggested_path"] == str(show / "Season 01" / "Season01.png")
    # What is recorded of the same titles' files is brought up to date first.
    assert refreshed == [
        {"item_ids": [1, 2], "roots_by_media_type": None}
        if chosen
        else {
            "item_ids": None,
            "roots_by_media_type": {
                MediaType.MOVIE: roots[0],
                MediaType.SHOW: roots[1],
            },
        }
    ]
