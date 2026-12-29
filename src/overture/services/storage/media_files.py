"""Writes, renames and deletes in media folders: the only code that changes them.

Every change is checked first: a file is written only under an image or theme
name beneath its trusted root, and only a regular file holding a JPEG or PNG
image, or MP3 audio, is renamed or deleted. No folder is ever created, renamed
or removed.
"""

lazy import logging
lazy import re
lazy import stat
lazy from dataclasses import dataclass
lazy from pathlib import Path

lazy from overture.db.ledger import ContentFacts, FileFacts
lazy from overture.utils.assets import (
    AUDIO_EXTENSIONS,
    IMAGE_EXTENSIONS,
    is_safe_asset_target,
    is_theme_file,
)
lazy from overture.utils.errors import ConflictError, OvertureError
lazy from overture.utils.file import staged_file, sync_directory
lazy from overture.utils.hashing import compute_bytes_hash, compute_file_hash
lazy from overture.utils.path import same_revision
lazy from overture.utils.threads import owned_thread

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class StoredFile:
    """The hash and stat revision of one asset file, taken together."""

    file_hash: str
    mtime_ns: int
    size: int

    def holding(self, content: ContentFacts) -> FileFacts:
        """Return the facts of the file, which holds *content*."""
        return FileFacts(
            self.file_hash,
            self.mtime_ns,
            self.size,
            content.fingerprint,
            content.width,
            content.height,
            content.duration,
        )


_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_JPEG_SIGNATURE = b"\xff\xd8\xff"


#: The sync bits an MPEG audio frame starts with.
_MPEG_FRAME = re.compile(rb"\xff[\xe0-\xff]")


def _holds_asset(name: str, head: bytes) -> bool:
    """Whether a file's extension and leading bytes make it an image or MP3.

    An image's bytes may be either format whatever its extension says, as
    servers read them.
    """
    suffix = Path(name).suffix.lower()
    if suffix in IMAGE_EXTENSIONS:
        return head.startswith((_PNG_SIGNATURE, _JPEG_SIGNATURE))
    if suffix in AUDIO_EXTENSIONS:
        # An ID3 tag, or straight away an MPEG audio frame's sync bits.
        return head.startswith(b"ID3") or _MPEG_FRAME.match(head) is not None
    return False


def _slot_paths(target: Path) -> list[Path]:
    """Return *target* and, for an image, its names in the other image formats.

    Overture reads ``poster.jpg`` and ``poster.png`` as the same slot, so a
    slot holds one of them at most.
    """
    suffix = target.suffix.lower()
    if suffix not in IMAGE_EXTENSIONS:
        return [target]
    return [
        target,
        *(target.with_suffix(ext) for ext in sorted(IMAGE_EXTENSIONS - {suffix})),
    ]


def _holds_other_file(path: Path, current: Path) -> bool:
    """Return whether *path* names a file other than *current*.

    On a case-insensitive filesystem, ``poster.jpg`` exists when only
    ``Poster.jpg`` does: that is *current* itself. A hard link has another
    name, so it still counts as another file.
    """
    if path.is_symlink():
        return True
    if not path.exists():
        return False
    return not (
        path.name.casefold() == current.name.casefold() and path.samefile(current)
    )


class PathTraversalError(OvertureError):
    """Raised when a resolved path escapes allowed boundaries."""


class TargetDirectoryMissingError(ConflictError):
    """Raised when a file write target directory does not exist."""


def _is_file(path: Path) -> bool:
    """Only confirmed absence is absence; propagate unavailable storage."""
    try:
        return stat.S_ISREG(path.stat().st_mode)
    except FileNotFoundError, NotADirectoryError:
        return False


def validate_target(target_path: str, trusted_root: str) -> tuple[Path, Path, Path]:
    """Resolve an image or theme target beneath a trusted root, changing nothing.

    Returns:
        The resolved root, the target's folder and the target.

    Raises:
        TargetDirectoryMissingError: When the root or the folder is missing.
        PathTraversalError: When the target escapes the root, is not an image
            or theme name, or names anything but a regular file.
    """
    missing = TargetDirectoryMissingError(
        f"Target directory does not exist: {Path(target_path).parent!r}. "
        "Download the media first so the folder is created by your media manager."
    )
    try:
        root = Path(trusted_root).resolve(strict=True)
        parent = Path(target_path).parent.resolve(strict=True)
    except OSError as exc:
        raise missing from exc

    target = parent / Path(target_path).name
    if not is_safe_asset_target(target):
        raise PathTraversalError(f"Not an image or theme file name: {target}")
    if not root.is_dir() or not parent.is_dir():
        raise missing
    if not target.is_relative_to(root):
        raise PathTraversalError(f"Path {target} escapes show root {root}")
    if target.is_symlink() or (target.exists() and not target.is_file()):
        raise PathTraversalError(f"Asset target is not a regular file: {target}")
    return root, parent, target


def _managed_file(path: Path, trusted_root: str | Path) -> Path | None:
    """Resolve the image or MP3 at *path* beneath *trusted_root*.

    Returns ``None`` when there is no file at *path*.

    Raises:
        PathTraversalError: When *path* escapes the root, or names anything
            but a regular file holding a JPEG or PNG image or MP3 audio.
        OSError: When the file cannot be read.
    """
    root = Path(trusted_root).resolve(strict=True)
    target = path.parent.resolve(strict=True) / path.name
    if not target.is_relative_to(root):
        raise PathTraversalError(f"Path {target} escapes the root {root}")
    try:
        info = target.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode):
        raise PathTraversalError(f"Asset is not a regular file: {target}")
    with target.open("rb") as stream:
        head = stream.read(len(_PNG_SIGNATURE))
    if not _holds_asset(target.name, head):
        raise PathTraversalError(f"Not an image or MP3: {target}")
    return target


def write_file(
    target_path: str,
    data: bytes,
    trusted_root: str,
    *,
    file_hash: str | None = None,
) -> StoredFile:
    """Atomically replace *target_path* beneath *trusted_root*.

    Raises:
        TargetDirectoryMissingError: When the target directory is missing.
        PathTraversalError: When the target escapes the trusted root.
        OSError: When the file cannot be written or committed.
    """
    root, parent, target = validate_target(target_path, trusted_root)
    # The slot's file in another image format goes once this one is in
    # place; one that is not an image stops the write before it starts.
    siblings = [
        sibling
        for path in _slot_paths(target)[1:]
        if (sibling := _managed_file(path, root)) is not None
    ]
    with staged_file(parent) as staged:
        staged.stream.write(data)
        staged.finish()
        # The folder may have been swapped for a link while it was written.
        if validate_target(target_path, trusted_root) != (
            root,
            parent,
            target,
        ):
            raise PathTraversalError("Asset target changed while it was being written")
        staged.place(target)

    for sibling in siblings:
        sibling.unlink(missing_ok=True)
    sync_directory(parent)

    written = target.stat()
    stored = StoredFile(
        file_hash=file_hash or compute_bytes_hash(data),
        mtime_ns=written.st_mtime_ns,
        size=written.st_size,
    )
    logger.debug(
        "Wrote %s (%d bytes, blake3 %s)",
        target,
        len(data),
        stored.file_hash[:12],
    )
    return stored


async def write_file_async(
    target_path: str,
    data: bytes,
    trusted_root: str,
    *,
    file_hash: str | None = None,
) -> StoredFile:
    """Write an asset without blocking the event loop."""
    return await owned_thread(
        write_file,
        target_path,
        data,
        trusted_root,
        file_hash=file_hash,
    )


def stored_file(target_path: str | Path) -> StoredFile | None:
    """Return the file's hash and stat revision, or ``None`` when absent.

    Returns ``None`` too when the file changed while it was being hashed,
    so the caller never pairs a hash with another revision's stat.
    """
    path = Path(target_path)
    try:
        before = path.stat()
    except FileNotFoundError, NotADirectoryError:
        return None
    if not stat.S_ISREG(before.st_mode):
        return None
    file_hash = compute_file_hash(path)
    try:
        after = path.stat()
    except FileNotFoundError, NotADirectoryError:
        return None
    if file_hash is None or not same_revision(before, after):
        return None
    return StoredFile(file_hash, before.st_mtime_ns, before.st_size)


def identical_file(target_path: str, file_hash: str) -> StoredFile | None:
    """Return the target when it already holds exactly these bytes.

    A target with a sibling image of another extension is not identical:
    writing it is what removes the sibling.
    """
    target = Path(target_path)
    if target.suffix.lower() in IMAGE_EXTENSIONS and any(
        _is_file(target.with_suffix(other))
        for other in IMAGE_EXTENSIONS - {target.suffix.lower()}
    ):
        return None
    stored = stored_file(target)
    return stored if stored is not None and stored.file_hash == file_hash else None


def delete_file(path: Path, trusted_root: str) -> bool:
    """Delete the image or theme at *path* beneath *trusted_root*.

    Only a regular file holding a JPEG or PNG image, or MP3 audio whose
    name says it is a theme, is deleted: whatever else a media folder
    holds stays. Returns whether there was a file to delete.

    Raises:
        PathTraversalError: When *path* escapes the root or names
            anything but an image or theme.
        OSError: When the file cannot be read or deleted.
    """
    if path.suffix.lower() in AUDIO_EXTENSIONS and not is_theme_file(path):
        raise PathTraversalError(f"Not a theme: {path}")
    target = _managed_file(path, trusted_root)
    if target is None:
        return False
    target.unlink()
    sync_directory(target.parent)
    logger.info("Deleted %s", target)
    return True


def rename_file(path: Path, target: Path, trusted_root: str) -> None:
    """Give the image or MP3 at *path* the asset name of *target*.

    The file stays in its folder, and nothing is replaced: a slot that
    holds another file, under *target*'s name or in another image format,
    is left as it is. Callers hold the item's asset lock, so Overture
    writes nothing to the slot meanwhile.

    Raises:
        FileNotFoundError: When *path* is gone.
        FileExistsError: When the slot holds another file.
        PathTraversalError: When *path* escapes the root or is not an
            image or MP3, or *target* is not an asset name in its folder.
        OSError: When the file cannot be renamed.
    """
    current = _managed_file(path, trusted_root)
    if current is None:
        raise FileNotFoundError(path)
    destination = current.parent / target.name
    if target.parent.resolve() != current.parent:
        raise PathTraversalError("A rename cannot move a file between folders")
    if not is_safe_asset_target(destination):
        raise PathTraversalError(f"Not an image or theme file name: {target}")
    if any(_holds_other_file(slot, current) for slot in _slot_paths(destination)):
        raise FileExistsError(destination)
    current.rename(destination)
    try:
        destination.chmod(0o644)
    except OSError as exc:
        logger.warning("Could not set permissions after a rename: %s", exc)
    sync_directory(current.parent)
    logger.info("Renamed %s to %s", current, destination.name)


async def delete_file_async(path: Path, trusted_root: str) -> bool:
    """Delete a managed asset without blocking the event loop."""
    return await owned_thread(delete_file, path, trusted_root)
