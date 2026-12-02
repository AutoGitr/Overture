"""The processes that decode, hash and draw images, apart from the API."""

lazy import asyncio
lazy import logging
lazy import multiprocessing
lazy import signal
lazy import string
lazy from collections.abc import Callable
lazy from concurrent.futures import Executor, ProcessPoolExecutor
lazy from concurrent.futures.process import BrokenProcessPool
lazy from pathlib import Path

lazy from ..domain import ArtStyle, ArtType
lazy from ..utils.generated_art import render_art
lazy from ..utils.image import render_thumb
lazy from ..utils.phash import (
    PHASH_SIZE,
    compute_phash_from_bytes,
    compute_phash_from_file,
)
lazy from ..utils.threads import owned_thread

#: Longest one image's decoding, hashing or drawing may take.
WORK_TIMEOUT_SECONDS = 30.0
#: Tasks a process runs before it is replaced: amortises its start while
#: returning what decoders keep of the memory they took.
TASKS_PER_WORKER = 1_000
PHASH_DISTANCE_STEPS = 32
PHASH_HEX_LENGTH = (PHASH_SIZE * PHASH_SIZE) // 4
DISTANCE_SCALE = max(1, (PHASH_SIZE * PHASH_SIZE) // PHASH_DISTANCE_STEPS)
logger = logging.getLogger(__name__)

_HEX_DIGITS = frozenset(string.hexdigits)


def _init_worker() -> None:
    signal.signal(signal.SIGINT, signal.SIG_IGN)


def _execute[T](function: Callable[..., T], *args: object) -> T:
    # Worker control-flow exceptions must not interrupt the API event loop.
    try:
        return function(*args)
    except (KeyboardInterrupt, SystemExit) as exc:
        raise OSError(f"Image worker operation interrupted: {exc}") from exc


def _parse_phash(value: str) -> int:
    """Parse the pHash format stored by Overture."""
    if len(value) != PHASH_HEX_LENGTH or any(c not in _HEX_DIGITS for c in value):
        raise ValueError("Invalid pHash fingerprint")
    return int(value, 16)


class ImageWorkers:
    """Owns the killable processes every image is decoded, hashed and drawn in.

    The API process never holds an image's pixels: a decoder's memory is
    returned when its process is replaced, and a hostile file can only stall
    or crash a worker, which is then replaced.
    """

    def __init__(self, size: int, *, executor: Executor | None = None) -> None:
        """Run at most *size* processes, or the work in *executor*."""
        self._size = size
        self._executor = executor
        self._slots = asyncio.Semaphore(size)
        self._replacement_lock = asyncio.Lock()
        self._work: set[asyncio.Task[object]] = set()
        self._closed = False
        self._unavailable = False

    def _get_executor(self) -> Executor:
        """Return executor."""
        if not self.healthy:
            raise OSError("Image workers are unavailable")
        if self._executor is None:
            self._executor = ProcessPoolExecutor(
                max_workers=self._size,
                max_tasks_per_child=TASKS_PER_WORKER,
                initializer=_init_worker,
                mp_context=multiprocessing.get_context("spawn"),
            )
        return self._executor

    @property
    def healthy(self) -> bool:
        """An unused pool is healthy; failed cleanup disables image work."""
        return not self._closed and not self._unavailable

    async def _retire(self, executor: Executor) -> None:
        async with self._replacement_lock:
            if self._executor is not executor:
                return
            try:
                await owned_thread(self._terminate, executor)
            except Exception:
                self._unavailable = True
                logger.exception("Image worker cleanup failed; image work unavailable")
                raise
            self._executor = None

    @staticmethod
    def _terminate(executor: Executor) -> None:
        if isinstance(executor, ProcessPoolExecutor):
            executor.kill_workers()
        executor.shutdown(wait=True, cancel_futures=True)

    async def _run[T](self, function: Callable[..., T], *args: object) -> T:
        # Retirement shuts down the pool off-loop. Do not submit to it while
        # shutdown is in progress, even if another task has released a slot.
        async with self._replacement_lock:
            executor = self._get_executor()
        try:
            future = asyncio.get_running_loop().run_in_executor(
                executor, _execute, function, *args
            )
            future.add_done_callback(
                lambda done: None if done.cancelled() else done.exception()
            )
            async with asyncio.timeout(WORK_TIMEOUT_SECONDS):
                return await asyncio.shield(future)
        except (BrokenProcessPool, TimeoutError) as exc:
            await self._retire(executor)
            logger.exception("Image worker failed; retired pool")
            raise OSError("Image worker failed") from exc

    async def _compute[T](self, function: Callable[..., T], *args: object) -> T:
        try:
            if not self.healthy:
                raise OSError("Image workers are unavailable")
            return await self._run(function, *args)
        finally:
            self._slots.release()

    async def _submit[T](self, function: Callable[..., T], *args: object) -> T:
        """Run in a worker slot, owning the work until the executor finishes it.

        Only the work holds a slot: callers fetch images before submitting, so
        a slow download never keeps a worker idle.
        """
        if not self.healthy:
            raise OSError("Image workers are unavailable")
        await self._slots.acquire()
        task = asyncio.create_task(self._compute(function, *args))
        self._work.add(task)
        task.add_done_callback(self._finished)
        return await asyncio.shield(task)

    def _finished(self, task: asyncio.Task[object]) -> None:
        self._work.discard(task)
        if not task.cancelled():
            task.exception()

    async def compute_from_bytes(self, image_bytes: bytes) -> str:
        """Return the perceptual hash of encoded image bytes."""
        return await self._submit(compute_phash_from_bytes, image_bytes)

    async def compute_from_file(self, file_path: str) -> str:
        """Hash in the worker without materializing the file in the API."""
        return await self._submit(compute_phash_from_file, str(Path(file_path)))

    async def render_thumb(self, path: Path, bounds: tuple[int, int]) -> bytes:
        """Return the image at *path* shrunk to fit *bounds*, as AVIF.

        Raises:
            UnsupportedImageFormatError: When the file is not a readable image
                within the pixel limit.
        """
        return await self._submit(render_thumb, path, bounds)

    async def render_art(
        self,
        art_type: ArtType,
        style: ArtStyle,
        title: str | None = None,
        subtitle: str | None = None,
    ) -> bytes:
        """Draw *title*, under *subtitle* if given, as a PNG of *art_type*."""
        return await self._submit(render_art, art_type, style, title, subtitle)

    @staticmethod
    def hamming_distance(hash1: str, hash2: str) -> int:
        """Compute a 32-step distance from perceptual hashes."""
        detail_distance = (_parse_phash(hash1) ^ _parse_phash(hash2)).bit_count()
        return (detail_distance + DISTANCE_SCALE - 1) // DISTANCE_SCALE

    def shutdown(self) -> None:
        """Prevent admission and terminate owned processes; safe to repeat."""
        self._closed = True
        executor = self._executor
        self._executor = None
        if executor is not None:
            self._terminate(executor)

    async def close(self) -> None:
        """Terminate processes and await every outstanding owner before teardown."""
        self._closed = True
        async with self._replacement_lock:
            await owned_thread(self.shutdown)
        tasks = tuple(self._work)
        for task in tasks:
            task.cancel()
        for task in tasks:
            try:
                await task
            except asyncio.CancelledError:
                pass
            except Exception:
                logger.exception("Image work failed during shutdown")
