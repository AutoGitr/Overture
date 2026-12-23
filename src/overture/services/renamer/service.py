"""Asset manager route-facing service operations."""

lazy from collections.abc import Callable, Hashable, Iterable, Mapping, Sequence
lazy from dataclasses import dataclass
lazy from datetime import datetime
lazy from functools import partial
lazy from pathlib import Path
lazy from typing import Any

lazy from overture.config import Settings
lazy from overture.db.session import Database
lazy from overture.domain import ServerAsset
lazy from overture.jobs.registry import BackgroundJobRegistry
lazy from overture.media_servers.registry import ProviderRegistry
lazy from overture.repositories.copies import CopyRepository
lazy from overture.repositories.media_items import MediaItemRepository
lazy from overture.schemas.common import StatusResponse
lazy from overture.schemas.library import LibraryChangeSource
lazy from overture.schemas.renamer import (
    AssetDeleteResponse,
    AssetDeleteResult,
    AssetRenameResponse,
    AssetRenameResult,
    DeleteRequest,
    DeleteStatus,
    RenameItem,
    RenameRequest,
    RenameStatus,
    ScanRequest,
)
lazy from overture.services.job_snapshots import patch_findings, require_findings
lazy from overture.services.local_assets.service import LocalAssets
lazy from overture.services.renamer.scan import run_scan
lazy from overture.services.servers.identity import ServerCopy
lazy from overture.services.storage import media_files
lazy from overture.services.storage.media_files import PathTraversalError
lazy from overture.services.storage.trusted_roots import (
    require_trusted_media_roots,
    validate_folders_under_trusted_roots,
)
lazy from overture.utils.assets import is_safe_asset_target
lazy from overture.utils.path import is_within_roots
lazy from overture.utils.threads import owned_thread
lazy from overture.ws.events import EventPublisher

#: What renaming or deleting one file came to.
type FileOutcome = AssetRenameResult | AssetDeleteResult


def _trusted_root(path: Path, allowed_roots: Sequence[str | Path]) -> str | None:
    """Return the trusted media root holding *path*, if any."""
    return next(
        (str(root) for root in allowed_roots if is_within_roots(path, [root])), None
    )


def _rename_asset(
    item: RenameItem, allowed_roots: Sequence[str | Path]
) -> AssetRenameResult:
    """Rename one listed file to the name the scan suggested."""
    current = Path(item.current_path)
    reason: str | None = None
    if not item.current_path or not item.suggested_path:
        reason = "Missing paths"
    elif (root := _trusted_root(current, allowed_roots)) is None:
        reason = "Unauthorized current path"
    else:
        try:
            media_files.rename_file(current, Path(item.suggested_path), root)
        except FileExistsError:
            return AssetRenameResult(
                current_path=item.current_path,
                status=RenameStatus.CONFLICT,
                reason="Target already exists",
            )
        except FileNotFoundError:
            reason = "Source not found"
        except (OSError, PathTraversalError) as exc:
            reason = str(exc)
    if reason is not None:
        return AssetRenameResult(
            current_path=item.current_path, status=RenameStatus.ERROR, reason=reason
        )
    return AssetRenameResult(
        current_path=item.current_path,
        suggested_path=item.suggested_path,
        status=RenameStatus.RENAMED,
    )


def _delete_asset(path: str, allowed_roots: Sequence[str | Path]) -> AssetDeleteResult:
    """Delete one listed file; never one Overture reads under its name."""
    current = Path(path)
    reason: str | None = None
    if is_safe_asset_target(current):
        reason = "Overture reads this file; it is not deleted here"
    elif (root := _trusted_root(current, allowed_roots)) is None:
        reason = "Unauthorized current path"
    else:
        try:
            if not media_files.delete_file(current, root):
                reason = "Source not found"
        except (OSError, PathTraversalError) as exc:
            reason = str(exc)
    if reason is not None:
        return AssetDeleteResult(
            current_path=path, status=DeleteStatus.ERROR, reason=reason
        )
    return AssetDeleteResult(current_path=path, status=DeleteStatus.DELETED)


def patch_issue(issue: dict[str, Any], outcomes: Mapping[str, FileOutcome]) -> None:
    """Apply the outcome *outcomes* has for the file of a scan's *issue*, if any."""
    result = outcomes.get(issue["current_path"])
    if result is None:
        return
    if result.status is RenameStatus.CONFLICT:
        issue["conflict"] = True
        return
    issue["rename_error"] = result.reason
    if result.status is RenameStatus.RENAMED:
        issue["renamed"] = True
    elif result.status is DeleteStatus.DELETED:
        issue["deleted"] = True


#: The item asset each canonical file name in the item's own folder holds.
_ITEM_FOLDER_ASSETS = frozendict(
    {
        asset.value: asset
        for asset in (ServerAsset.POSTER, ServerAsset.BACKGROUND, ServerAsset.THEME)
    }
)


@dataclass(slots=True, frozen=True)
class _Owner:
    """The item a renamed file belongs to, if any."""

    item_id: int | None
    #: The file is in the item's own folder rather than a season folder.
    item_folder: bool


class RenamerService:
    """Scan media folders for misnamed art and rename or delete what a scan found."""

    def __init__(
        self,
        *,
        background_jobs: BackgroundJobRegistry,
        publisher: EventPublisher,
        app_config: Settings,
        local_assets: LocalAssets,
        provider_registry: ProviderRegistry,
        database: Database,
    ) -> None:
        self._jobs = background_jobs
        self._providers = provider_registry
        self._publisher = publisher
        self._config = app_config
        self._local_assets = local_assets
        self._asset_storage = local_assets.asset_storage
        self._database = database

    async def start_scan(
        self,
        body: ScanRequest,
    ) -> StatusResponse:
        """Start an asset scan in the background."""
        await validate_folders_under_trusted_roots(
            self._database, body.movie_folders + body.show_folders
        )

        return StatusResponse.start(
            started=self._jobs.library_gate.start(
                "renamer",
                self._jobs.renamer,
                lambda context: run_scan(
                    body,
                    context,
                    app_config=self._config,
                    local_assets=self._local_assets,
                    database=self._database,
                ),
            )
        )

    def stop_scan(self) -> StatusResponse:
        """Stop a running asset scan."""
        return StatusResponse.stop(stopping=self._jobs.renamer.request_stop())

    async def _owners(self, paths: Iterable[str]) -> dict[str, _Owner]:
        """Return the item whose folder, or a season folder of it, holds each file."""
        folders = {path: Path(path).parent for path in paths}
        async with self._database.read_session() as session:
            items = await MediaItemRepository(session).by_folder_paths(
                {str(f) for folder in folders.values() for f in (folder, folder.parent)}
            )
        owners: dict[str, _Owner] = {}
        for path, folder in folders.items():
            owner = _Owner(None, item_folder=False)
            for candidate in (folder, folder.parent):
                item = items.get(str(candidate))
                if item is not None and item.id is not None:
                    owner = _Owner(item.id, candidate == folder)
                    break
            owners[path] = owner
        return owners

    async def _change[R: (AssetRenameResult, AssetDeleteResult)](
        self, path: str, owner: _Owner, change: Callable[[], R]
    ) -> tuple[_Owner, R]:
        """Run *change* to the file at *path* under its owner's asset lock."""
        key = owner.item_id or f"folder:{Path(path).parent}"
        async with self._asset_storage.asset_locks.acquire(key):
            return owner, await owned_thread(change)

    async def _refresh_servers(
        self, changed: Sequence[tuple[int, _Owner, FileOutcome]]
    ) -> None:
        """Ask every server holding an item whose files changed to reload it.

        Only the item-level assets that now carry their canonical name are
        unlocked; a season poster is the season's, so it unlocks nothing on
        the item. A refresh does not prove the server adopted the file.
        """
        assets: dict[int, set[ServerAsset]] = {}
        for item_id, owner, outcome in changed:
            unlock = assets.setdefault(item_id, set())
            if not owner.item_folder or not isinstance(outcome, AssetRenameResult):
                continue
            if outcome.suggested_path is not None and (
                asset := _ITEM_FOLDER_ASSETS.get(Path(outcome.suggested_path).stem)
            ):
                unlock.add(asset)
        async with self._database.read_session() as session:
            copies = await CopyRepository(session).of_items(list(assets))
        for item_id, unlock in assets.items():
            for copy in copies[item_id]:
                if (
                    copy.removed_at is not None
                    or not self._providers.configured_server_id(copy.server_id)
                ):
                    continue
                owner = ServerCopy(
                    self._providers.get(copy.server_id), copy.server_item_id
                )
                await owner.refresh(f"item {item_id}", unlock=unlock)

    async def delete_assets(self, body: DeleteRequest) -> AssetDeleteResponse:
        """Delete files the last scan listed and persist the outcomes in it.

        Only JPEG, PNG and MP3 files are deleted, and never a file Overture
        reads under its name. Servers holding an item reload it, so one
        that showed a deleted file shows Overture's.

        Raises:
            ConflictError: When the scan named is not the last one, or did
                not list a file.
        """
        await self._require_issues(
            body.snapshot_finished_at, body.paths, lambda row: row["current_path"]
        )
        allowed_roots = await require_trusted_media_roots(self._database)
        owners = await self._owners(body.paths)
        outcomes = [
            await self._change(
                path, owners[path], partial(_delete_asset, path, allowed_roots)
            )
            for path in body.paths
        ]
        await self._settle_files(outcomes, DeleteStatus.DELETED, "renamer.delete")
        results = [result for _, result in outcomes]
        await self._mark_issues(body.snapshot_finished_at, results)
        return AssetDeleteResponse(results=results)

    async def _require_issues(
        self,
        finished_at: datetime,
        requested: Iterable[Hashable],
        key: Callable[[dict[str, Any]], Hashable],
    ) -> None:
        """Reject files the scan that ended at *finished_at* did not list."""
        await require_findings(
            self._jobs.renamer,
            finished_at,
            requested,
            key=key,
            database=self._database,
            stale_message="Asset scan results are stale; reopen the popup",
        )

    async def _mark_issues(
        self, finished_at: datetime, results: Sequence[FileOutcome]
    ) -> None:
        """Keep what a rename or delete did to each issue in the scan's result."""
        outcomes = {result.current_path: result for result in results}
        await patch_findings(
            self._jobs.renamer,
            finished_at,
            partial(patch_issue, outcomes=outcomes),
            database=self._database,
            publisher=self._publisher,
        )

    async def _settle_files(
        self,
        outcomes: Sequence[tuple[_Owner, FileOutcome]],
        done: RenameStatus | DeleteStatus,
        source: LibraryChangeSource,
    ) -> None:
        """Record the changed items' files and have their servers reload them."""
        changed = [
            (item_id, owner, result)
            for owner, result in outcomes
            if result.status is done and (item_id := owner.item_id) is not None
        ]
        if changed:
            await self._local_assets.reconcile(
                item_ids={item_id for item_id, _, _ in changed},
                source=source,
            )
            await self._refresh_servers(changed)

    async def rename_assets(
        self,
        body: RenameRequest,
    ) -> AssetRenameResponse:
        """Rename selected assets and persist their outcomes in the scan snapshot."""
        await self._require_issues(
            body.snapshot_finished_at,
            ((item.current_path, item.suggested_path) for item in body.renames),
            lambda row: (row["current_path"], row["suggested_path"]),
        )
        allowed_roots = await require_trusted_media_roots(self._database)
        owners = await self._owners(item.current_path for item in body.renames)
        outcomes = [
            await self._change(
                item.current_path,
                owners[item.current_path],
                partial(_rename_asset, item, allowed_roots),
            )
            for item in body.renames
        ]
        results = [result for _, result in outcomes]
        await self._settle_files(outcomes, RenameStatus.RENAMED, "renamer.rename")
        await self._mark_issues(body.snapshot_finished_at, results)
        return AssetRenameResponse(results=results)
