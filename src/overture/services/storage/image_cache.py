"""The images Overture shows, kept in the config directory.

Local artwork is never shown from the media folders. Each image is kept under
the BLAKE3 hash of its bytes, the hash its art slot records, in one of two
content-addressed folders, where ``xx`` is the hash's first byte:

* The cache holds ``originals/xx/<hash>.jpg`` or ``.png``, each file exactly
  as it was read, and ``thumbs/xx/<hash>.avif``, the thumbnail every view
  shows, rendered from the original the first time it is asked for. It can be
  deleted whenever: a media folder's image is read again on demand, a link
  fetched again and generated art drawn again.
* The uploads hold ``xx/<hash>.jpg`` or ``.png``, the images people uploaded.
  Overture holds their only copy, so it never deletes one.

Entries never change once written, so a URL that names a hash can be cached
for good. Reading an original looks in the uploads first.
"""

lazy import os
lazy import re
lazy import stat
lazy from collections.abc import Collection
lazy from contextlib import AbstractContextManager, suppress
lazy from dataclasses import dataclass, field
lazy from pathlib import Path

lazy from overture.db.ledger import ContentFacts
lazy from overture.domain import THUMB_BOUNDS
lazy from overture.services.image_workers import ImageWorkers
lazy from overture.services.storage.content import Content
lazy from overture.services.storage.media_files import PathTraversalError
lazy from overture.utils.assets import SAVED_EXTENSIONS
lazy from overture.utils.errors import ConflictError
lazy from overture.utils.file import StagedFile, staged_file, staged_leftovers
lazy from overture.utils.hashing import (
    compute_bytes_hash,
    compute_file_hash,
    copy_with_hash,
)
lazy from overture.utils.image import (
    SAVED_MEDIA_TYPES,
    THUMB_EXTENSION,
    inspect_saved_image,
)
lazy from overture.utils.locks import KeyedLock
lazy from overture.utils.path import is_within_roots, real_path
lazy from overture.utils.threads import owned_thread

_ORIGINALS = "originals"
_THUMBS = "thumbs"
#: Where an entry is written before it is moved into place, so a reader never
#: finds half of one. Each folder stages its own, so placing an entry is a
#: rename within one filesystem. Only entries are ever named by a hash.
_STAGING = "staging"
_UPLOAD_STAGING = ".staging"
_HASH = re.compile(r"[0-9a-f]{64}")


def _regular_stat(path: Path) -> os.stat_result | None:
    try:
        file_stat = path.stat()
    except FileNotFoundError, NotADirectoryError:
        return None
    return file_stat if stat.S_ISREG(file_stat.st_mode) else None


def _touch(path: Path) -> bool:
    """Mark a kept entry as just used, so pruning spares it; whether it is there."""
    try:
        os.utime(path)
    except FileNotFoundError:
        return False
    return True


@dataclass(frozen=True, slots=True)
class CachedOriginal:
    """An image kept exactly as it was read, and the hash it is kept under."""

    file_hash: str
    path: Path
    width: int | None = field(default=None, compare=False)
    height: int | None = field(default=None, compare=False)
    stat: os.stat_result | None = field(default=None, compare=False)

    @property
    def extension(self) -> str:
        """The file extension the image is saved under."""
        return self.path.suffix

    @property
    def media_type(self) -> str:
        """The media type the image's bytes are encoded as."""
        return SAVED_MEDIA_TYPES[self.path.suffix]


@dataclass(frozen=True, slots=True)
class CacheUsage:
    """How many files one part of the cache holds, and their bytes."""

    files: int = 0
    size_bytes: int = 0


@dataclass(frozen=True, slots=True)
class ImageCacheUsage:
    """What the cache and the uploads hold on disk."""

    originals: CacheUsage
    thumbs: CacheUsage
    uploads: CacheUsage


class ImageCache:
    """Keep, find and prune the images shown for local artwork."""

    def __init__(self, root: Path, uploads: Path, *, workers: ImageWorkers) -> None:
        """Keep images under *root* and *uploads*, rendering thumbnails in *workers*."""
        self._root = root
        self._uploads = uploads
        self._workers = workers
        self._thumb_locks = KeyedLock[str]()

    @staticmethod
    def _path(folder: Path, file_hash: str, extension: str) -> Path:
        if not _HASH.fullmatch(file_hash):
            raise ValueError("An image is named by the BLAKE3 hash of its bytes")
        return folder / file_hash[:2] / f"{file_hash}{extension}"

    def _entry(self, kind: str, file_hash: str, extension: str) -> Path:
        return self._path(self._root / kind, file_hash, extension)

    def _upload_entry(self, file_hash: str, extension: str) -> Path:
        return self._path(self._uploads, file_hash, extension)

    def _find_original(self, file_hash: str) -> CachedOriginal | None:
        if not _HASH.fullmatch(file_hash):
            return None
        for extension in SAVED_EXTENSIONS:
            for path in (
                self._upload_entry(file_hash, extension),
                self._entry(_ORIGINALS, file_hash, extension),
            ):
                if (file_stat := _regular_stat(path)) is not None:
                    return CachedOriginal(file_hash, path, stat=file_stat)
        return None

    async def original(self, file_hash: str) -> CachedOriginal | None:
        """Return the kept original with this hash, or ``None`` when there is none."""
        return await owned_thread(self._find_original, file_hash)

    def _find_thumb(self, file_hash: str) -> tuple[Path, os.stat_result] | None:
        if not _HASH.fullmatch(file_hash):
            return None
        path = self._entry(_THUMBS, file_hash, THUMB_EXTENSION)
        if (file_stat := _regular_stat(path)) is not None:
            return path, file_stat
        return None

    async def existing_thumb(
        self, file_hash: str
    ) -> tuple[Path, os.stat_result] | None:
        """Return the kept thumbnail and its stat, or ``None`` when there is none."""
        return await owned_thread(self._find_thumb, file_hash)

    def _staged(self, *, upload: bool) -> AbstractContextManager[StagedFile]:
        """Stage a new file in the uploads' or the cache's own staging folder."""
        staging = self._uploads / _UPLOAD_STAGING if upload else self._root / _STAGING
        staging.mkdir(parents=True, exist_ok=True)
        return staged_file(staging)

    @staticmethod
    def _place(staged: StagedFile, destination: Path) -> None:
        """Place a staged file, making its folder inside the cache or uploads."""
        destination.parent.mkdir(parents=True, exist_ok=True)
        staged.place(destination)

    def _import_original(self, path: Path, root: Path) -> CachedOriginal:
        if not path.is_file():
            raise FileNotFoundError(path)
        if not is_within_roots(path, [real_path(root)]):
            raise PathTraversalError(f"Image {path} is outside {root}")
        with self._staged(upload=False) as staged:
            file_hash = copy_with_hash(path, staged.stream)
            staged.finish()
            image = inspect_saved_image(staged.path)
            destination = self._entry(_ORIGINALS, file_hash, image.extension)
            # An entry is named by the hash of its bytes, so one already
            # there holds these.
            if not _touch(destination):
                self._place(staged, destination)
        return CachedOriginal(
            file_hash, destination, width=image.width, height=image.height
        )

    async def import_original(self, path: Path, root: Path) -> CachedOriginal:
        """Keep the image file at *path*, inside *root*, with its thumbnail.

        Raises:
            FileNotFoundError: When *path* is not a file.
            PathTraversalError: When *path* resolves outside *root*.
            UnsupportedImageFormatError: When the file is not a readable JPEG
                or PNG within the pixel limit; nothing is kept.
            OSError: When the file cannot be read or kept.
        """
        original = await owned_thread(self._import_original, path, root)
        await self.thumb(original)
        return original

    def _store(self, data: bytes, *, upload: bool) -> CachedOriginal:
        image = inspect_saved_image(data)
        file_hash = compute_bytes_hash(data)
        destination = (
            self._upload_entry(file_hash, image.extension)
            if upload
            else self._entry(_ORIGINALS, file_hash, image.extension)
        )
        # An upload is the only copy, so one that does not hold its bytes, as
        # a crash may leave, is written again; a cached copy can be fetched.
        if (
            compute_file_hash(destination) != file_hash
            if upload
            else not _touch(destination)
        ):
            with self._staged(upload=upload) as staged:
                staged.stream.write(data)
                self._place(staged, destination)
        return CachedOriginal(file_hash, destination)

    async def keep(self, data: bytes, *, upload: bool = False) -> Content:
        """Keep the JPEG or PNG *data* with its thumbnail, and describe it.

        An *upload* is kept for good, apart from the cache.

        Raises:
            UnsupportedImageFormatError: When *data* is not a readable JPEG or
                PNG within the pixel limit; nothing is kept.
            OSError: When the image cannot be kept.
        """
        original = await owned_thread(self._store, data, upload=upload)
        await self.thumb(original)
        return await self._content(original, data)

    async def read(self, file_hash: str) -> Content:
        """Read a kept image back.

        Raises:
            ConflictError: When Overture does not hold it.
        """
        original = await self.original(file_hash)
        if original is None:
            raise ConflictError("The uploaded image is no longer kept; upload it again")
        return await self._content(
            original, await owned_thread(original.path.read_bytes)
        )

    async def _content(self, original: CachedOriginal, data: bytes) -> Content:
        image = await owned_thread(inspect_saved_image, data)
        facts = ContentFacts(
            original.file_hash,
            await self._workers.compute_from_file(original.path),
            image.width,
            image.height,
        )
        return Content(data, facts, original.extension)

    def _keep_thumb(self, destination: Path, data: bytes) -> None:
        with self._staged(upload=False) as staged:
            staged.stream.write(data)
            self._place(staged, destination)

    async def thumb(self, original: CachedOriginal) -> Path:
        """Return the thumbnail of *original*, rendering it on first use.

        Raises:
            UnsupportedImageFormatError: When the original cannot be rendered.
            OSError: When the thumbnail cannot be kept.
        """
        path = self._entry(_THUMBS, original.file_hash, THUMB_EXTENSION)
        if await owned_thread(path.is_file):
            return path
        async with self._thumb_locks.acquire(original.file_hash):
            # Another request may have rendered it while this one waited.
            if await owned_thread(path.is_file):
                return path
            data = await self._workers.render_thumb(original.path, THUMB_BOUNDS)
            await owned_thread(self._keep_thumb, path, data)
        return path

    @staticmethod
    def _unlink_older(path: Path, older_than: float) -> bool:
        """Delete a file last written before *older_than*; return whether it did."""
        try:
            if path.stat().st_mtime >= older_than:
                return False
            path.unlink()
        except FileNotFoundError:
            return False
        return True

    def _prune(self, keep: Collection[str], older_than: float) -> int:
        removed = 0
        for kind in (_ORIGINALS, _THUMBS):
            for shard in (self._root / kind).glob("*"):
                for path in shard.glob("*"):
                    if path.stem in keep:
                        continue
                    removed += self._unlink_older(path, older_than)
                with suppress(OSError):
                    shard.rmdir()
        # A staged file is a write that was interrupted, never an entry.
        for staging in (self._root / _STAGING, self._uploads / _UPLOAD_STAGING):
            # Only old ones go: a write may be staging one now.
            for path in staged_leftovers(staging) if staging.is_dir() else []:
                removed += self._unlink_older(path, older_than)
        return removed

    @staticmethod
    def _usage_of(folder: Path) -> CacheUsage:
        sizes = [
            file_stat.st_size
            for path in folder.glob("*/*")
            if _HASH.fullmatch(path.stem)
            and (file_stat := _regular_stat(path)) is not None
        ]
        return CacheUsage(files=len(sizes), size_bytes=sum(sizes))

    def _usage(self) -> ImageCacheUsage:
        return ImageCacheUsage(
            originals=self._usage_of(self._root / _ORIGINALS),
            thumbs=self._usage_of(self._root / _THUMBS),
            uploads=self._usage_of(self._uploads),
        )

    async def usage(self) -> ImageCacheUsage:
        """Count the cached originals and thumbnails, the uploads, and their bytes."""
        return await owned_thread(self._usage)

    async def prune(self, keep: Collection[str], *, older_than: float) -> int:
        """Delete unkept cached image files last written before *older_than*.

        The uploads are never deleted.

        *older_than* is a time in seconds since the epoch. The age spares an
        image being kept for a slot that is not recorded yet, as keeping one
        that is already there marks it used, and a leftover of a write that
        was interrupted is removed with the rest.

        Returns:
            How many files were deleted.
        """
        return await owned_thread(self._prune, keep, older_than)
