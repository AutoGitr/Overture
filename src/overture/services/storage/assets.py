"""Local asset discovery and target resolution."""

lazy import logging
lazy import os
lazy from collections.abc import Collection, Sequence
lazy from pathlib import Path

lazy from overture.config import Settings
lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.models.season import Season
lazy from overture.domain import ITEM_ART_TYPES, ArtType, ServerType
lazy from overture.services.storage.media_files import TargetDirectoryMissingError
lazy from overture.utils.assets import (
    ITEM_ASSET_CANDIDATES,
    THEME_FILENAME,
    season_poster_candidates,
    season_poster_filename,
)
lazy from overture.utils.errors import ConflictError
lazy from overture.utils.hashing import compute_file_hash
lazy from overture.utils.locks import KeyedLock
lazy from overture.utils.threads import owned_thread

logger = logging.getLogger(__name__)


class MissingLocalPathError(ConflictError):
    """A local file operation names an item only a media server holds."""


def require_folder_path(item: MediaItem) -> str:
    """Return an item's local folder path or raise a clear local-file error."""
    if not item.folder_path:
        raise MissingLocalPathError(
            "Item has no folder_path; local file operations require "
            "a media-server item with a filesystem path."
        )
    return item.folder_path


class FolderListing:
    """Answer which files and folders exist, listing each folder once.

    A lookup reads its folder with one ``scandir`` on first use and answers
    every later lookup in that folder from it, so finding an item's artwork,
    theme and season folders costs one listing per folder instead of a stat
    per candidate name. Use one listing for one inspection: it never sees
    changes made after a folder was read.
    """

    def __init__(self) -> None:
        self._folders: dict[Path, dict[str, os.DirEntry[str]]] = {}
        self._stats: dict[Path, os.stat_result | None] = {}

    def _entry(self, path: Path) -> os.DirEntry[str] | None:
        folder = path.parent
        entries = self._folders.get(folder)
        if entries is None:
            try:
                with os.scandir(folder) as listing:
                    entries = {entry.name: entry for entry in listing}
            except FileNotFoundError, NotADirectoryError:
                entries = {}
            self._folders[folder] = entries
        return entries.get(path.name)

    def is_file(self, path: Path) -> bool:
        """Only confirmed absence is absence; propagate unavailable storage."""
        entry = self._entry(path)
        return entry is not None and entry.is_file()

    def is_dir(self, path: Path) -> bool:
        """Return whether *path* is a directory, following symlinks."""
        entry = self._entry(path)
        return entry is not None and entry.is_dir()

    def _stat(self, path: Path) -> os.stat_result | None:
        if path not in self._stats:
            try:
                self._stats[path] = path.stat()
            except FileNotFoundError, NotADirectoryError:
                self._stats[path] = None
        return self._stats[path]

    def same_folder(self, first: Path, second: Path) -> bool:
        """Return whether two paths name the same existing directory."""
        if first == second:
            return True
        one, other = self._stat(first), self._stat(second)
        return (
            one is not None
            and other is not None
            and (one.st_dev, one.st_ino) == (other.st_dev, other.st_ino)
        )


def _first_existing(
    folder: Path, candidates: Sequence[str], listing: FolderListing
) -> Path | None:
    return next(
        (folder / name for name in candidates if listing.is_file(folder / name)),
        None,
    )


class AssetStorage:
    """Resolve and discover local media assets."""

    def __init__(self, *, app_config: Settings) -> None:
        self._app_config = app_config
        self.asset_locks = KeyedLock[int | str]()

    @property
    def _server_types(self) -> list[ServerType]:
        """The configured servers' kinds, the lead's first, whose names are read."""
        return list(
            dict.fromkeys(server.type for server in self._app_config.MEDIA_SERVERS)
        )

    @staticmethod
    def resolve_theme_path(folder_path: str) -> str:
        """Resolve the target path for a local theme audio file."""
        return str(Path(folder_path) / THEME_FILENAME)

    def resolve_art_paths(
        self,
        folder_path: str,
        art_type: ArtType,
        ext: str = ".jpg",
        *,
        season_folder_path: str | None = None,
        season_num: int | None = None,
        naming: Collection[ServerType] = (),
    ) -> list[str]:
        """Resolve where an image goes, under every name the *naming* servers read.

        Servers that share a folder can name an asset differently; a season
        poster then goes under each name, in the folder each server reads it
        from. Without *naming*, every configured server's names are used.

        Raises:
            TargetDirectoryMissingError: When no server's season folder is known.
        """
        if not art_type.owned_by_season:
            return [str(Path(folder_path) / f"{art_type}{ext}")]
        if season_num is None or season_num < 0:
            raise ValueError("A season poster requires a valid season number")
        listing = FolderListing()
        paths: list[str] = []
        for server in naming or self._server_types:
            dest_folder = self._resolve_season_folder(
                show_root=folder_path,
                season_num=season_num,
                season_folder_path=season_folder_path,
                listing=listing,
                plex=server is ServerType.PLEX,
            )
            if dest_folder is not None:
                paths.append(
                    str(dest_folder / season_poster_filename(server, season_num, ext))
                )
        if not paths:
            raise TargetDirectoryMissingError(
                f"Season folder is not known for season {season_num}; "
                "sync the item after its season directory has been created."
            )
        return list(dict.fromkeys(paths))

    def _resolve_season_folder(
        self,
        show_root: str | None,
        season_num: int | None,
        season_folder_path: str | None,
        *,
        listing: FolderListing,
        plex: bool,
    ) -> Path | None:
        """Resolve the same safe season location for reads and writes.

        Plex reads a season's poster from the show's folder too; Jellyfin and
        Emby read only a season folder of its own.
        """
        if season_folder_path:
            folder = Path(season_folder_path)
        else:
            if not show_root or season_num is None:
                return None
            probed = self.probe_season_folder(show_root, season_num, listing=listing)
            if not probed and not plex:
                return None
            folder = Path(probed or show_root)
        if show_root and not plex and listing.same_folder(folder, Path(show_root)):
            return None
        return folder

    @staticmethod
    def probe_season_folder(
        show_root: str,
        season_num: int,
        *,
        listing: FolderListing | None = None,
    ) -> str | None:
        """Try common Sonarr season subfolder names under show_root."""
        listing = listing or FolderListing()
        root = Path(show_root)
        if season_num == 0:
            candidates = ["Specials", "Season 00", "Season00"]
        else:
            candidates = [
                f"Season {season_num:02d}",
                f"Season{season_num:02d}",
                f"Season {season_num}",
            ]
        for name in candidates:
            p = root / name
            if listing.is_dir(p):
                return str(p)
        return None

    def find_local_art_path(
        self,
        art_type: ArtType,
        *,
        item: MediaItem,
        season: Season | None = None,
        listing: FolderListing | None = None,
    ) -> Path | None:
        """Return the local artwork path when a managed file exists.

        Pass one *listing* to every lookup of an inspection, so each folder is
        read once.
        """
        if not item.folder_path:
            return None
        listing = listing or FolderListing()
        if art_type in ITEM_ART_TYPES:
            return _first_existing(
                Path(item.folder_path), ITEM_ASSET_CANDIDATES[art_type], listing
            )
        if art_type is ArtType.SEASON_POSTER and season is not None:
            paths = self.season_poster_paths(item, season, listing=listing)
            return paths[0] if paths else None
        return None

    @staticmethod
    def local_theme_path(
        item: MediaItem, *, listing: FolderListing | None = None
    ) -> Path | None:
        """Return the local theme path for an item when it exists."""
        if not item or not item.folder_path:
            return None
        path = Path(item.folder_path) / THEME_FILENAME
        return path if (listing or FolderListing()).is_file(path) else None

    def season_poster_paths(
        self, item: MediaItem, season: Season, *, listing: FolderListing | None = None
    ) -> list[Path]:
        """Return every season poster any configured server would read, in use order."""
        listing = listing or FolderListing()
        found: list[Path] = []
        for server in self._server_types:
            folder = self._resolve_season_folder(
                item.folder_path,
                season.season_num,
                season.folder_path,
                listing=listing,
                plex=server is ServerType.PLEX,
            )
            if folder is None:
                continue
            candidates = season_poster_candidates(server, season.season_num)
            if item.folder_path and listing.same_folder(folder, Path(item.folder_path)):
                # A root-level poster belongs to the show, never the season.
                candidates = [
                    name for name in candidates if Path(name).stem != "poster"
                ]
            found += [
                folder / name for name in candidates if listing.is_file(folder / name)
            ]
        return list(dict.fromkeys(found))

    @staticmethod
    async def file_hash_async(target_path: str | Path) -> str | None:
        """Hash an asset without blocking the event loop."""
        return await owned_thread(compute_file_hash, target_path)
