"""The processes that decode, hash and draw images, apart from the API."""

lazy import asyncio
lazy import logging
lazy import multiprocessing
lazy import os
lazy import signal
lazy from collections import deque
lazy from collections.abc import Callable
lazy from concurrent.futures import Executor, ProcessPoolExecutor
lazy from concurrent.futures.process import BrokenProcessPool
lazy from pathlib import Path

lazy from overture.domain import ArtStyle, ArtType
lazy from overture.utils.errors import OvertureError
lazy from overture.utils.generated_art import render_art
lazy from overture.utils.image import render_thumb
lazy from overture.utils.phash import compute_phash_from_bytes, compute_phash_from_file
lazy from overture.utils.process import child_environment
lazy from overture.utils.threads import owned_thread
lazy from overture.utils.waiting import someone_waits

#: Longest one image's decoding, hashing or drawing may take.
WORK_TIMEOUT_SECONDS = 30.0
#: Tasks a process runs before it is replaced: amortises its start while
#: returning what decoders keep of the memory they took.
TASKS_PER_WORKER = 1_000
logger = logging.getLogger(__name__)


class _Slots:
    """Worker slots, handed to waited-on work before background work.

    A run can queue many images at once; a page waiting on one thumbnail
    takes the next free slot instead of waiting behind all of them.
    """

    def __init__(self, size: int) -> None:
        self._free = size
        self._waiting: tuple[deque[asyncio.Future[None]], ...] = (deque(), deque())

    async def acquire(self, *, waited_on: bool) -> None:
        """Take a slot, waiting for one behind earlier work of the same kind."""
        if self._free:
            self._free -= 1
            return
        turn = asyncio.get_running_loop().create_future()
        self._waiting[0 if waited_on else 1].append(turn)
        try:
            await turn
        except asyncio.CancelledError:
            # Handed a slot just as it was cancelled: pass the slot on.
            if turn.done() and not turn.cancelled():
                self.release()
            raise

    def release(self) -> None:
        """Hand the slot to the next waiter, waited-on work first, or free it."""
        for queue in self._waiting:
            while queue:
                turn = queue.popleft()
                if not turn.done():
                    turn.set_result(None)
                    return
        self._free += 1


def init_worker() -> None:
    """Prepare a worker process: the server handles Ctrl+C, and no secret stays.

    A worker decodes files from anywhere, so it keeps no secret to leak.
    """
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    kept = child_environment()
    os.environ.clear()
    os.environ.update(kept)


def _execute[T](function: Callable[..., T], *args: object) -> T:
    # Worker control-flow exceptions must not interrupt the API event loop.
    try:
        return function(*args)
    except (KeyboardInterrupt, SystemExit) as exc:
        raise OvertureError(f"Image worker operation interrupted: {exc}") from exc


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
        self._slots = _Slots(size)
        self._replacement_lock = asyncio.Lock()
        self._work: set[asyncio.Task[object]] = set()
        self._closed = False
        self._unavailable = False

    def _get_executor(self) -> Executor:
        """Return executor."""
        if not self.healthy:
            raise OvertureError("Image workers are unavailable")
        if self._executor is None:
            self._executor = ProcessPoolExecutor(
                max_workers=self._size,
                max_tasks_per_child=TASKS_PER_WORKER,
                initializer=init_worker,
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
            raise OvertureError("Image worker failed") from exc

    async def _compute[T](self, function: Callable[..., T], *args: object) -> T:
        try:
            if not self.healthy:
                raise OvertureError("Image workers are unavailable")
            return await self._run(function, *args)
        finally:
            self._slots.release()

    async def _submit[T](self, function: Callable[..., T], *args: object) -> T:
        """Run in a worker slot, owning the work until the executor finishes it.

        Only the work holds a slot: callers fetch images before submitting, so
        a slow download never keeps a worker idle. Work someone waits on,
        by :func:`~overture.utils.waiting.someone_waits`, takes a free slot
        before background work.
        """
        if not self.healthy:
            raise OvertureError("Image workers are unavailable")
        await self._slots.acquire(waited_on=someone_waits())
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
