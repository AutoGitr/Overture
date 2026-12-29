"""Asset manager route-facing service operations."""

lazy from collections.abc import Callable, Iterable, Sequence
lazy from dataclasses import dataclass
lazy from pathlib import Path

lazy from overture.config import Settings
lazy from overture.db.session import Database
lazy from overture.domain import JobKind, ServerAsset
lazy from overture.jobs.registry import Jobs
lazy from overture.media_servers.registry import ProviderRegistry
lazy from overture.repositories.copies import CopyRepository
lazy from overture.repositories.media_items import MediaItemRepository
lazy from overture.schemas.common import StatusResponse
lazy from overture.schemas.job_snapshots import FindingSelection
lazy from overture.schemas.renamer import (
    AssetIssue,
    ScanRequest,
)
lazy from overture.services.job_snapshots import (
    chosen_findings,
    update_findings,
)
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


def _trusted_root(path: Path, allowed_roots: Sequence[str | Path]) -> str | None:
    """Return the trusted media root holding *path*, if any."""
    return next(
        (str(root) for root in allowed_roots if is_within_roots(path, [root])), None
    )


def _rename(issue: AssetIssue, allowed_roots: Sequence[str | Path]) -> AssetIssue:
    """Rename one file to the name the scan suggested; return its issue as it stands."""
    current = Path(issue.current_path)
    if (root := _trusted_root(current, allowed_roots)) is None:
        return _failed(issue, "Unauthorized current path")
    try:
        media_files.rename_file(current, Path(issue.suggested_path), root)
    except FileExistsError:
        return issue.model_copy(update={"conflict": True})
    except FileNotFoundError:
        return _failed(issue, "Source not found")
    except (OSError, PathTraversalError) as exc:
        return _failed(issue, str(exc))
    return issue.model_copy(update={"renamed": True, "rename_error": None})


def _delete(issue: AssetIssue, allowed_roots: Sequence[str | Path]) -> AssetIssue:
    """Delete one file, never one Overture reads; return its issue as it stands."""
    current = Path(issue.current_path)
    if is_safe_asset_target(current):
        return _failed(issue, "Overture reads this file; it is not deleted here")
    if (root := _trusted_root(current, allowed_roots)) is None:
        return _failed(issue, "Unauthorized current path")
    try:
        if not media_files.delete_file(current, root):
            return _failed(issue, "Source not found")
    except (OSError, PathTraversalError) as exc:
        return _failed(issue, str(exc))
    return issue.model_copy(update={"deleted": True, "rename_error": None})


def _failed(issue: AssetIssue, reason: str) -> AssetIssue:
    return issue.model_copy(update={"rename_error": reason})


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
        jobs: Jobs,
        publisher: EventPublisher,
        app_config: Settings,
        local_assets: LocalAssets,
        provider_registry: ProviderRegistry,
        database: Database,
    ) -> None:
        self._jobs = jobs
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
            started=self._jobs.start(
                JobKind.RENAMER,
                lambda job: run_scan(
                    job,
                    body,
                    app_config=self._config,
                    local_assets=self._local_assets,
                    database=self._database,
                ),
            )
        )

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

    async def rename_assets(self, chosen: FindingSelection) -> None:
        """Rename files of the last scan to the names it suggested.

        Raises:
            ConflictError: When the run named is not the last scan, or has no
                such finding.
        """
        await self._change(chosen, _rename)

    async def delete_assets(self, chosen: FindingSelection) -> None:
        """Delete files of the last scan.

        Only JPEG, PNG and MP3 files are deleted, and never a file Overture
        reads under its name. Servers holding an item reload it, so one that
        showed a deleted file shows Overture's.

        Raises:
            ConflictError: When the run named is not the last scan, or has no
                such finding.
        """
        await self._change(chosen, _delete)

    async def _change(
        self,
        chosen: FindingSelection,
        change: Callable[[AssetIssue, Sequence[str | Path]], AssetIssue],
    ) -> None:
        """Change the files of *chosen* issues, and keep each outcome in the scan."""
        scan = self._jobs[JobKind.RENAMER]
        issues = await chosen_findings(
            scan, chosen, AssetIssue, database=self._database
        )
        allowed_roots = await require_trusted_media_roots(self._database)
        owners = await self._owners(issue.current_path for issue in issues.values())
        outcomes: dict[int, AssetIssue] = {}
        for place, issue in issues.items():
            owner = owners[issue.current_path]
            key = owner.item_id or f"folder:{Path(issue.current_path).parent}"
            async with self._asset_storage.asset_locks.acquire(key):
                outcomes[place] = await owned_thread(change, issue, allowed_roots)
        changed = [
            (item_id, owner, issue)
            for issue in outcomes.values()
            if issue.renamed or issue.deleted
            if (item_id := (owner := owners[issue.current_path]).item_id) is not None
        ]
        if changed:
            await self._local_assets.reconcile(
                item_ids={item_id for item_id, _, _ in changed}
            )
            await self._refresh_servers(changed)
        await update_findings(
            scan,
            chosen.run_id,
            outcomes,
            database=self._database,
            publisher=self._publisher,
        )

    async def _refresh_servers(
        self, changed: Sequence[tuple[int, _Owner, AssetIssue]]
    ) -> None:
        """Ask every server holding an item whose files changed to reload it.

        Only the item-level assets that now carry their canonical name are
        unlocked; a season poster is the season's, so it unlocks nothing on
        the item. A refresh does not prove the server adopted the file.
        """
        assets: dict[int, set[ServerAsset]] = {}
        for item_id, owner, issue in changed:
            unlock = assets.setdefault(item_id, set())
            if (
                owner.item_folder
                and issue.renamed
                and (asset := _ITEM_FOLDER_ASSETS.get(Path(issue.suggested_path).stem))
            ):
                unlock.add(asset)
        async with self._database.read_session() as session:
            copies = await CopyRepository(session).of_items(list(assets))
        for item_id, unlock in assets.items():
            for copy in copies[item_id]:
                provider = self._providers.find(copy.server_id)
                if copy.removed_at is not None or provider is None:
                    continue
                owner = ServerCopy(provider, copy.server_item_id)
                await owner.refresh(f"item {item_id}", unlock=unlock)
