"""Inspect local artwork files and record what they contain.

What a file holds is recorded as :class:`~overture.db.ledger.FileFacts` taken
here or by a finished download, through the ledger. An
unchanged stat revision reuses the recorded facts, so a refresh only reads a
file that has changed. Reading one keeps it in the image cache, and its
fingerprint and size are taken from that copy, so the media folder is read once.
"""

lazy import logging
lazy import os
lazy from collections.abc import Collection
lazy from dataclasses import dataclass
lazy from pathlib import Path

lazy from sqlmodel.ext.asyncio.session import AsyncSession

lazy from overture.db.ledger import FileFacts, local_file, read_asset, record_file
lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.models.season import Season
lazy from overture.db.session import Database
lazy from overture.db.stored import stored_id
lazy from overture.domain import ITEM_ART_TYPES, ArtType
lazy from overture.repositories.seasons import SeasonRepository
lazy from overture.services.image_workers import ImageWorkers
lazy from overture.services.items.completion import auto_unmonitor_completed
lazy from overture.services.storage.assets import (
    AssetStorage,
    FolderListing,
    require_folder_path,
)
lazy from overture.services.storage.image_cache import ImageCache
lazy from overture.services.storage.media_files import PathTraversalError
lazy from overture.utils.failures import EXPECTED_ERRORS
lazy from overture.utils.image import UnsupportedImageFormatError
lazy from overture.utils.path import same_revision
lazy from overture.utils.threads import owned_thread
lazy from overture.utils.time import utc_now

logger = logging.getLogger(__name__)


class _Unreadable:
    """Marker for a file that exists but changed or failed while being read."""


UNREADABLE = _Unreadable()


@dataclass(frozen=True, slots=True)
class _SlotProbe:
    owner: MediaItem | Season
    art_type: ArtType
    #: The facts recorded for the slot's file.
    known: FileFacts | None
    #: The file, and the item folder it must lie inside.
    path: Path | None = None
    root: Path | None = None
    #: Whether the file is still the one recorded.
    unchanged: bool = False
    #: Whether the image cache holds an unchanged file's copy and thumbnail.
    cached: bool = False


@dataclass(frozen=True, slots=True)
class _SlotChange:
    owner_type: type[MediaItem | Season]
    owner_id: int
    art_type: ArtType
    before: FileFacts | None
    after: FileFacts | None


class LocalArtInspector:
    """Read local artwork files into the facts their slots record."""

    def __init__(
        self,
        asset_storage: AssetStorage,
        image_workers: ImageWorkers,
        image_cache: ImageCache,
    ) -> None:
        self._asset_storage = asset_storage
        self._image_workers = image_workers
        self._image_cache = image_cache

    async def inspect(
        self, path: Path, root: Path, known: FileFacts | None
    ) -> FileFacts | _Unreadable:
        """Return the facts of the file at *path*, which lies inside *root*.

        Returns:
            The facts, reusing *known* while the stat revision is unchanged, or
            ``UNREADABLE`` when the file changed or failed while being read,
            so the caller keeps the previous record and tries again later.
        """
        try:
            before = await owned_thread(path.stat)
        except OSError:
            return UNREADABLE
        if known is not None and _unchanged(known, before):
            return known

        try:
            original = await self._image_cache.import_original(path, root)
            await self._image_cache.thumb(original)
        except UnsupportedImageFormatError, PathTraversalError:
            # Not an image that can be shown, but its bytes are still recorded.
            original = None
        except OSError:
            return UNREADABLE
        if original is None:
            file_hash = await self._asset_storage.file_hash_async(path)
            if file_hash is None:
                return UNREADABLE
        else:
            file_hash = original.file_hash
        # The cached copy is read from the config directory, not the media folder.
        source = path if original is None else original.path

        fingerprint = (
            known.fingerprint
            if known is not None and known.file_hash == file_hash
            else None
        )
        if fingerprint is None:
            try:
                fingerprint = await self._image_workers.compute_from_file(str(source))
            except EXPECTED_ERRORS as exc:
                # The file exists and its bytes are known; only the image could
                # not be decoded. Record that rather than pretending it is gone.
                logger.warning("Could not fingerprint %s: %s", path, exc)
        try:
            after = await owned_thread(path.stat)
        except OSError:
            return UNREADABLE
        if not same_revision(before, after):
            return UNREADABLE
        return FileFacts(
            file_hash=file_hash,
            file_mtime_ns=before.st_mtime_ns,
            file_size=before.st_size,
            fingerprint=fingerprint,
            width=(original.width or None) if original is not None else None,
            height=(original.height or None) if original is not None else None,
        )

    async def _recache(self, known: FileFacts, path: Path, root: Path) -> bool:
        """Put an unchanged image's copy and thumbnail back in the cache.

        Returns:
            Whether the image could be read into the cache.
        """
        try:
            original = await self._image_cache.original(
                known.file_hash
            ) or await self._image_cache.import_original(path, root)
            await self._image_cache.thumb(original)
        except UnsupportedImageFormatError, PathTraversalError, OSError:
            return False
        return True

    def _cached(self, known: FileFacts) -> bool:
        """Return whether an unchanged image's copy and thumbnail are in the cache."""
        return (
            known.width is None
            or known.height is None
            or (
                self._image_cache.has_original(known.file_hash)
                and self._image_cache.has_thumb(known.file_hash)
            )
        )

    def _locate(
        self,
        art_type: ArtType,
        item: MediaItem,
        season: Season | None,
        listing: FolderListing,
    ) -> _SlotProbe:
        """Find one slot's file and stat it, on a worker thread."""
        owner = season or item
        known = local_file(read_asset(owner, art_type.server_asset))
        path = self._asset_storage.find_local_art_path(
            art_type, item=item, season=season, listing=listing
        )
        if path is None:
            return _SlotProbe(owner, art_type, known)
        root = Path(require_folder_path(item))
        try:
            unchanged = known is not None and _unchanged(known, path.stat())
        except OSError:
            unchanged = False
        return _SlotProbe(
            owner,
            art_type,
            known,
            path,
            root,
            unchanged=unchanged,
            cached=unchanged and known is not None and self._cached(known),
        )

    def _probe(
        self,
        item: MediaItem,
        seasons: list[Season],
        art_types: Collection[ArtType],
        listing: FolderListing,
    ) -> tuple[dict[int, tuple[str | None, str | None]], list[_SlotProbe]]:
        """Locate and stat an item's slots of *art_types* in one worker-thread call.

        A season whose recorded folder lies outside the show is probed for its
        folder first, and its poster is looked for there.
        """
        slots = [
            self._locate(art_type, item, None, listing)
            for art_type in ITEM_ART_TYPES
            if art_type in art_types
        ]
        folders: dict[int, tuple[str | None, str | None]] = {}
        for season in seasons:
            if (probed := self._moved_season_folder(item, season, listing)) is not None:
                folders[stored_id(season)] = (season.folder_path, probed)
                season.folder_path = probed
            slots.append(self._locate(ArtType.SEASON_POSTER, item, season, listing))
        return folders, slots

    async def _observe(self, probe: _SlotProbe) -> _SlotChange | None:
        """Return the change one probed slot records, reading only a changed file."""
        owner = probe.owner
        known = probe.known
        if probe.path is None or probe.root is None:
            after = None
        elif known is not None and probe.unchanged:
            if probe.cached or await self._recache(known, probe.path, probe.root):
                return None
            # An image the cache cannot take back is read again in full, so its
            # record says what the file is now.
            after = await self.inspect(probe.path, probe.root, None)
        else:
            after = await self.inspect(probe.path, probe.root, known)
        if isinstance(after, _Unreadable) or after == known:
            return None
        return _SlotChange(type(owner), stored_id(owner), probe.art_type, known, after)

    async def refresh_item(
        self,
        item: MediaItem,
        seasons: list[Season],
        database: Database,
        *,
        art_types: Collection[ArtType],
        listing: FolderListing,
    ) -> bool:
        """Record the current files of an item's and its *seasons'* *art_types*.

        *item* and *seasons* are the rows as read before the files are. Files
        are read with no transaction open, and every unchanged slot costs one
        stat in a single worker-thread call. A slot is written only if its
        recorded facts are still the ones inspected, so a download or another
        refresh that finished meanwhile is never overwritten.

        Returns:
            Whether any recorded fact or season folder changed.
        """
        # An item without a folder has no files; it records only its uploads.
        if item.folder_path is None:
            return False
        folders, probes = await owned_thread(
            self._probe, item, seasons, art_types, listing
        )
        changes = [change for probe in probes if (change := await self._observe(probe))]
        if not changes and not folders:
            return False
        async with database.write_session() as session:
            parent = await session.get(MediaItem, stored_id(item))
            if parent is None or parent.folder_path != item.folder_path:
                return False
            changed = await _apply(session, parent, folders, changes)
            if changed:
                await auto_unmonitor_completed(session, parent)
        return changed

    def _moved_season_folder(
        self, item: MediaItem, season: Season, listing: FolderListing
    ) -> str | None:
        """Return a season's probed folder when its recorded one is outside the show."""
        if not item.folder_path or (
            season.folder_path
            and Path(season.folder_path).is_relative_to(item.folder_path)
        ):
            return None
        probed = self._asset_storage.probe_season_folder(
            item.folder_path, season.season_num, listing=listing
        )
        return probed if probed != season.folder_path else None


def _unchanged(known: FileFacts, stat: os.stat_result) -> bool:
    """Return whether *known* still describes a file with this stat."""
    return (
        known.file_mtime_ns == stat.st_mtime_ns
        and known.file_size == stat.st_size
        and known.fingerprint is not None
    )


async def _apply(
    session: AsyncSession,
    parent: MediaItem,
    folders: dict[int, tuple[str | None, str | None]],
    changes: list[_SlotChange],
) -> bool:
    """Write inspected changes whose rows still hold what was inspected."""
    seasons: dict[int | None, Season] = (
        {
            season.id: season
            for season in await SeasonRepository(session).list_for_item(parent.id)
        }
        if parent.id is not None
        and (folders or any(change.owner_type is Season for change in changes))
        else {}
    )
    changed = False
    moved: set[int] = set()
    for season_id, (expected, probed) in folders.items():
        current = seasons.get(season_id)
        if current is None or current.folder_path != expected:
            moved.add(season_id)
            continue
        current.folder_path = probed
        session.add(current)
        changed = True
    for change in changes:
        if change.owner_type is Season and change.owner_id in moved:
            continue
        owner = seasons.get(change.owner_id) if change.owner_type is Season else parent
        kind = change.art_type.server_asset
        if owner is None or local_file(read_asset(owner, kind)) != change.before:
            continue
        record_file(owner, kind, change.after, at=utc_now())
        session.add(owner)
        changed = True
    return changed
