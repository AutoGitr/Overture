"""Asset rename validation, filesystem outcomes, and snapshot updates."""

lazy import asyncio
lazy import errno
lazy from collections.abc import Collection
lazy from pathlib import Path
lazy from typing import Any

lazy import pytest
lazy from sqlmodel.ext.asyncio.session import AsyncSession

lazy from overture.config import Settings
lazy from overture.db.session import Database
lazy from overture.domain import MediaType, ServerAsset
lazy from overture.jobs.registry import BackgroundJobRegistry
lazy from overture.schemas.common import Status
lazy from overture.schemas.renamer import (
    AssetDeleteResult,
    DeleteRequest,
    DeleteStatus,
    RenameItem,
    RenameRequest,
    ScanRequest,
)
lazy from overture.services.local_assets.service import LocalAssets
lazy from overture.services.renamer import service
lazy from overture.services.renamer.service import RenamerService, patch_rename_snapshot
lazy from overture.services.storage.assets import AssetStorage
lazy from overture.utils.errors import ConflictError
lazy from overture.utils.time import utc_now
lazy from tests.helpers.factories import JPEG, MP3
lazy from tests.helpers.media_servers import served_item
lazy from tests.helpers.publishers import NullEventPublisher
lazy from tests.helpers.runtime_helpers import (
    FINISHED,
    NoopProviderRegistry,
    RecordingPublisher,
    job_event,
    make_local_assets,
    scan_issue,
)
lazy from tests.helpers.waits import HANG_GUARD


def _asset_service(
    jobs: BackgroundJobRegistry,
    publisher: NullEventPublisher,
    *,
    app_config: Settings,
    database: Database,
    config_dir: Path,
    local_assets: LocalAssets | None = None,
    provider: object | None = None,
) -> RenamerService:
    return RenamerService(
        background_jobs=jobs,
        publisher=publisher,
        app_config=app_config,
        config_dir=config_dir,
        local_assets=local_assets
        or make_local_assets(
            app_config=app_config,
            database=database,
            asset_storage=AssetStorage(app_config=app_config),
        ),
        provider_registry=NoopProviderRegistry(provider),
        database=database,
    )


async def _rename(
    asset_service: RenamerService,
    jobs: BackgroundJobRegistry,
    *renames: tuple[Path, Path],
) -> list[str]:
    """Rename files the last scan suggested, returning each outcome's status."""
    items = [
        RenameItem(current_path=str(current), suggested_path=str(suggested))
        for current, suggested in renames
    ]
    jobs.renamer.save_snapshot(
        "renamer.completed",
        job_event(
            "renamer.completed",
            {
                "finished_at": FINISHED,
                "issues": [
                    scan_issue(item.current_path, item.suggested_path) for item in items
                ],
            },
        ),
    )
    response = await asset_service.rename_assets(
        RenameRequest(snapshot_finished_at=FINISHED, renames=items)
    )
    return [result.status for result in response.results]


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


async def test_rename_batch_preserves_conflicts_and_records_success(
    tmp_path: Path,
    database: Database,
    monkeypatch: pytest.MonkeyPatch,
    *,
    app_config: Settings,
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
    jobs = BackgroundJobRegistry(publisher)
    jobs.renamer.save_snapshot(
        "renamer.completed",
        job_event(
            "renamer.completed",
            {
                "finished_at": FINISHED,
                "issues": [
                    scan_issue(str(source), str(target)),
                    scan_issue(str(conflict), str(background)),
                ],
            },
        ),
    )

    asset_service = _asset_service(
        jobs,
        publisher,
        app_config=app_config,
        database=database,
        config_dir=tmp_path,
    )
    response = await asset_service.rename_assets(
        RenameRequest(
            snapshot_finished_at=FINISHED,
            renames=[
                RenameItem(current_path=str(source), suggested_path=str(target)),
                RenameItem(current_path=str(conflict), suggested_path=str(background)),
            ],
        ),
    )

    assert [result.status for result in response.results] == ["renamed", "conflict"]
    assert target.read_bytes() == JPEG + b"poster"
    assert not source.exists()
    assert conflict.read_bytes() == JPEG + b"replacement"
    assert background.read_bytes() == JPEG + b"existing"
    assert jobs.renamer.final_snapshot is not None
    assert (
        jobs.renamer.final_snapshot.payload.model_dump(mode="json")["issues"][0][
            "renamed"
        ]
        is True
    )


@pytest.mark.parametrize(
    ("current_name", "suggested_name", "reason"),
    [
        ("", "poster.jpg", "Missing paths"),
        ("cover.jpg", "", "Missing paths"),
        ("../outside.jpg", "poster.jpg", "Unauthorized current path"),
        ("cover.jpg", "../poster.jpg", "between folders"),
        ("cover.jpg", "movie.mkv", "Not an image or theme file name"),
        ("cover.jpg", "nested/poster.jpg", "between folders"),
        ("movie.mkv", "poster.jpg", "Not an image or MP3"),
        ("missing.jpg", "poster.jpg", "Source not found"),
    ],
)
async def test_invalid_renames_leave_files_untouched(
    tmp_path: Path,
    database: Database,
    monkeypatch: pytest.MonkeyPatch,
    current_name: str,
    suggested_name: str,
    reason: str,
    *,
    app_config: Settings,
) -> None:
    async def roots(_session: AsyncSession) -> list[Path]:
        return [tmp_path]

    monkeypatch.setattr(service, "require_trusted_media_roots", roots)
    (tmp_path / "nested").mkdir()
    source = tmp_path / "cover.jpg"
    source.write_bytes(JPEG + b"original")
    (tmp_path / "movie.mkv").write_bytes(b"media")
    publisher = NullEventPublisher()
    jobs = BackgroundJobRegistry(publisher)
    rename = RenameItem(
        current_path=str(tmp_path / current_name) if current_name else "",
        suggested_path=str(tmp_path / suggested_name) if suggested_name else "",
    )
    jobs.renamer.save_snapshot(
        "renamer.completed",
        job_event(
            "renamer.completed",
            {
                "finished_at": FINISHED,
                "issues": [scan_issue(rename.current_path, rename.suggested_path)],
            },
        ),
    )
    asset_service = _asset_service(
        jobs,
        publisher,
        app_config=app_config,
        database=database,
        config_dir=tmp_path,
    )
    response = await asset_service.rename_assets(
        RenameRequest(
            snapshot_finished_at=FINISHED,
            renames=[rename],
        ),
    )
    result = response.results[0]
    assert result.status == "error"
    assert reason in (result.reason or "")
    assert source.read_bytes() == JPEG + b"original"
    assert not (tmp_path / "poster.jpg").exists()


async def test_rename_reports_filesystem_failure_without_changing_source(
    tmp_path: Path,
    database: Database,
    monkeypatch: pytest.MonkeyPatch,
    *,
    app_config: Settings,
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
    jobs = BackgroundJobRegistry(publisher)
    rename = RenameItem(
        current_path=str(source),
        suggested_path=str(tmp_path / "poster.jpg"),
    )
    jobs.renamer.save_snapshot(
        "renamer.completed",
        job_event(
            "renamer.completed",
            {
                "finished_at": FINISHED,
                "issues": [scan_issue(rename.current_path, rename.suggested_path)],
            },
        ),
    )
    asset_service = _asset_service(
        jobs,
        publisher,
        app_config=app_config,
        database=database,
        config_dir=tmp_path,
    )
    response = await asset_service.rename_assets(
        RenameRequest(
            snapshot_finished_at=FINISHED,
            renames=[rename],
        ),
    )
    assert response.results[0].status == "error"
    assert "filesystem unavailable" in (response.results[0].reason or "")
    assert source.read_bytes() == JPEG + b"original"
    assert not (tmp_path / "poster.jpg").exists()


@pytest.mark.parametrize("symlink_source", [True, False])
async def test_rename_does_not_follow_source_or_destination_symlinks(
    tmp_path: Path,
    database: Database,
    monkeypatch: pytest.MonkeyPatch,
    symlink_source: bool,
    *,
    app_config: Settings,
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
    jobs = BackgroundJobRegistry(publisher)
    rename = RenameItem(current_path=str(source), suggested_path=str(target))
    jobs.renamer.save_snapshot(
        "renamer.completed",
        job_event(
            "renamer.completed",
            {
                "finished_at": FINISHED,
                "issues": [scan_issue(rename.current_path, rename.suggested_path)],
            },
        ),
    )
    asset_service = _asset_service(
        jobs,
        publisher,
        app_config=app_config,
        database=database,
        config_dir=tmp_path,
    )
    response = await asset_service.rename_assets(
        RenameRequest(
            snapshot_finished_at=FINISHED,
            renames=[rename],
        ),
    )

    assert response.results[0].status == ("error" if symlink_source else "conflict")
    assert original.read_bytes() == JPEG + b"original"
    assert source.read_bytes() == (
        JPEG + b"original" if symlink_source else JPEG + b"source"
    )
    if not symlink_source:
        assert target.is_symlink()


async def test_rename_rejects_paths_not_returned_by_the_scan(
    tmp_path: Path,
    database: Database,
    *,
    app_config: Settings,
) -> None:
    authorised = tmp_path / "authorised.jpg"
    forged = tmp_path / "forged.jpg"
    target = tmp_path / "poster.jpg"
    forged.write_bytes(JPEG + b"unchanged")
    publisher = NullEventPublisher()
    jobs = BackgroundJobRegistry(publisher)
    jobs.renamer.save_snapshot(
        "renamer.completed",
        job_event(
            "renamer.completed",
            {
                "finished_at": FINISHED,
                "issues": [scan_issue(str(authorised), str(target))],
            },
        ),
    )

    asset_service = _asset_service(
        jobs,
        publisher,
        app_config=app_config,
        database=database,
        config_dir=tmp_path,
    )
    with pytest.raises(ConflictError):
        await asset_service.rename_assets(
            RenameRequest(
                snapshot_finished_at=FINISHED,
                renames=[
                    RenameItem(current_path=str(forged), suggested_path=str(target))
                ],
            ),
        )

    assert forged.read_bytes() == JPEG + b"unchanged"


async def test_a_case_only_rename_succeeds_on_any_filesystem(
    tmp_path: Path,
    database: Database,
    monkeypatch: pytest.MonkeyPatch,
    *,
    app_config: Settings,
) -> None:
    async def roots(_session: AsyncSession) -> list[Path]:
        return [tmp_path]

    monkeypatch.setattr(service, "require_trusted_media_roots", roots)
    movie = tmp_path / "Movie"
    movie.mkdir()
    (movie / "Poster.jpg").write_bytes(JPEG + b"poster")
    (movie / "Theme.MP3").write_bytes(MP3 + b"theme")
    jobs = BackgroundJobRegistry(NullEventPublisher())
    asset_service = _asset_service(
        jobs,
        NullEventPublisher(),
        app_config=app_config,
        database=database,
        config_dir=tmp_path,
    )

    statuses = await _rename(
        asset_service,
        jobs,
        (movie / "Poster.jpg", movie / "poster.jpg"),
        (movie / "Theme.MP3", movie / "theme.mp3"),
    )

    assert statuses == ["renamed", "renamed"]
    assert _names(movie) == ["poster.jpg", "theme.mp3"]


async def test_a_rename_never_leaves_a_slot_in_two_image_formats(
    tmp_path: Path,
    database: Database,
    monkeypatch: pytest.MonkeyPatch,
    *,
    app_config: Settings,
) -> None:
    async def roots(_session: AsyncSession) -> list[Path]:
        return [tmp_path]

    monkeypatch.setattr(service, "require_trusted_media_roots", roots)
    (tmp_path / "cover.jpg").write_bytes(JPEG + b"cover")
    (tmp_path / "poster.png").write_bytes(JPEG + b"existing")
    jobs = BackgroundJobRegistry(NullEventPublisher())
    asset_service = _asset_service(
        jobs,
        NullEventPublisher(),
        app_config=app_config,
        database=database,
        config_dir=tmp_path,
    )

    statuses = await _rename(
        asset_service, jobs, (tmp_path / "cover.jpg", tmp_path / "poster.jpg")
    )

    assert statuses == ["conflict"]
    assert (tmp_path / "cover.jpg").read_bytes() == JPEG + b"cover"
    assert not (tmp_path / "poster.jpg").exists()


async def test_renames_refresh_the_owning_item_and_its_server_copy(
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
    jobs = BackgroundJobRegistry(NullEventPublisher())
    asset_service = _asset_service(
        jobs,
        NullEventPublisher(),
        app_config=app_config,
        database=database,
        config_dir=tmp_path,
        local_assets=local_assets,
        provider=provider,
    )

    statuses = await _rename(
        asset_service,
        jobs,
        (show / "cover.jpg", show / "poster.jpg"),
        (season / "folder.jpg", season / "Season01.jpg"),
    )

    assert statuses == ["renamed", "renamed"]
    # The season folder's rename refreshes the show's records too.
    assert reconciled == [{"item_ids": {7}, "source": "renamer.rename"}]
    # The show poster is unlocked; the season poster is not the show's.
    assert provider.refreshed == [("plex-7", ["poster"])]


async def _delete(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *paths: Path,
    app_config: Settings,
    database: Database,
) -> tuple[list[tuple[str, str | None]], list[dict[str, Any]]]:
    """Delete files the last scan listed; return each outcome and the scan's rows."""

    async def roots(_session: AsyncSession) -> list[Path]:
        return [tmp_path / "media"]

    monkeypatch.setattr(service, "require_trusted_media_roots", roots)
    publisher = NullEventPublisher()
    jobs = BackgroundJobRegistry(publisher)
    jobs.renamer.save_snapshot(
        "renamer.completed",
        job_event(
            "renamer.completed",
            {
                "finished_at": FINISHED,
                "issues": [
                    scan_issue(str(path), str(path.with_name("poster.jpg")))
                    for path in paths
                ],
            },
        ),
    )
    asset_service = _asset_service(
        jobs, publisher, app_config=app_config, database=database, config_dir=tmp_path
    )
    response = await asset_service.delete_assets(
        DeleteRequest(snapshot_finished_at=FINISHED, paths=[str(p) for p in paths])
    )
    snapshot = jobs.renamer.final_snapshot
    assert snapshot is not None
    return (
        [(result.status, result.reason) for result in response.results],
        snapshot.payload.model_dump(mode="json")["issues"],
    )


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

    outcomes, issues = await _delete(
        tmp_path,
        monkeypatch,
        extra,
        poster,
        notes,
        app_config=app_config,
        database=database,
    )

    assert outcomes[0] == ("deleted", None)
    assert outcomes[1] == (
        "error",
        "Overture reads this file; it is not deleted here",
    )
    assert outcomes[2][0] == "error"
    assert "Not an image or MP3" in (outcomes[2][1] or "")
    assert not extra.exists()
    assert poster.exists()
    assert notes.exists()
    assert [issue.get("deleted") for issue in issues] == [True, None, None]


async def test_delete_refuses_files_the_last_scan_did_not_list(
    tmp_path: Path,
    database: Database,
    *,
    app_config: Settings,
) -> None:
    folder = tmp_path / "media"
    folder.mkdir()
    other = folder / "cover.jpg"
    other.write_bytes(JPEG + b"cover")
    publisher = NullEventPublisher()
    jobs = BackgroundJobRegistry(publisher)
    jobs.renamer.save_snapshot(
        "renamer.completed",
        job_event("renamer.completed", {"finished_at": FINISHED, "issues": []}),
    )
    asset_service = _asset_service(
        jobs, publisher, app_config=app_config, database=database, config_dir=tmp_path
    )

    with pytest.raises(ConflictError):
        await asset_service.delete_assets(
            DeleteRequest(snapshot_finished_at=FINISHED, paths=[str(other)])
        )
    assert other.exists()


async def test_delete_says_which_files_it_could_not_remove(
    tmp_path: Path,
    database: Database,
    monkeypatch: pytest.MonkeyPatch,
    *,
    app_config: Settings,
) -> None:
    (tmp_path / "media").mkdir()

    outcomes, issues = await _delete(
        tmp_path,
        monkeypatch,
        tmp_path / "media" / "gone.jpg",
        tmp_path / "elsewhere" / "cover.jpg",
        app_config=app_config,
        database=database,
    )

    assert outcomes == [
        ("error", "Source not found"),
        ("error", "Unauthorized current path"),
    ]
    assert [issue["rename_error"] for issue in issues] == [
        "Source not found",
        "Unauthorized current path",
    ]


def test_a_scan_keeps_the_rows_no_outcome_is_for() -> None:
    payload = {"issues": [{"current_path": "/a.jpg"}, {"current_path": "/b.jpg"}]}

    patched = patch_rename_snapshot(
        payload, [AssetDeleteResult(current_path="/b.jpg", status=DeleteStatus.DELETED)]
    )

    assert patched["issues"] == [
        {"current_path": "/a.jpg"},
        {"current_path": "/b.jpg", "deleted": True},
    ]


async def test_a_server_that_dropped_the_title_is_not_asked_to_reload_it(
    tmp_path: Path,
    database: Database,
    monkeypatch: pytest.MonkeyPatch,
    *,
    app_config: Settings,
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
    jobs = BackgroundJobRegistry(NullEventPublisher())
    asset_service = _asset_service(
        jobs,
        NullEventPublisher(),
        app_config=app_config,
        database=database,
        config_dir=tmp_path,
        provider=provider,
    )

    statuses = await _rename(
        asset_service,
        jobs,
        *((folder / "one.jpg", folder / "Season01.jpg") for folder in folders.values()),
    )

    assert statuses == ["renamed", "renamed"]
    assert provider.refreshed == [("Held", [])]


async def test_a_scan_runs_in_the_background_over_trusted_folders(
    tmp_path: Path, database: Database, *, app_config: Settings
) -> None:
    folder = tmp_path / "movies" / "Movie"
    folder.mkdir(parents=True)
    (folder / "cover.jpg").write_bytes(JPEG + b"cover")
    async with database.write_session() as session:
        session.add(
            served_item(
                media_type=MediaType.MOVIE, title="Movie", folder_path=str(folder)
            )
        )
    publisher = RecordingPublisher()
    jobs = BackgroundJobRegistry(publisher)
    asset_service = _asset_service(
        jobs,
        publisher,
        app_config=app_config,
        database=database,
        config_dir=tmp_path,
    )

    started = await asset_service.start_scan(
        ScanRequest(movie_folders=[str(folder.parent)], show_folders=[])
    )

    async def finished() -> bool:
        return jobs.renamer.final_snapshot is not None

    await asyncio.wait_for(publisher.wait_until(finished), HANG_GUARD)
    assert started.status is Status.STARTED
    snapshot = jobs.renamer.final_snapshot
    assert snapshot is not None
    assert snapshot.event == "renamer.completed"
