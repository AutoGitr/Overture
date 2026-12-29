"""Bounded in-memory caches, and one computation for callers that share it."""

lazy import asyncio
lazy import logging
lazy import math
lazy import time
lazy from collections.abc import Awaitable, Callable, Hashable
lazy from functools import partial
lazy from typing import Any

logger = logging.getLogger(__name__)


class TimedCache[KeyT: Hashable, ValueT]:
    """Holds each value for *ttl_seconds*, and at most *maxsize*: the last ones set."""

    def __init__(
        self,
        maxsize: int,
        ttl_seconds: float = math.inf,
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._maxsize = maxsize
        self._ttl = ttl_seconds
        self._clock = clock
        #: Each value with when it goes stale, the one set longest ago first.
        self._data: dict[KeyT, tuple[float, ValueT]] = {}

    def get(self, key: KeyT) -> ValueT | None:
        """Return the value under *key*, or None when there is none still fresh."""
        stale_at, value = self._data.get(key, (-math.inf, None))
        return value if self._clock() < stale_at else None

    def set(self, key: KeyT, value: ValueT) -> None:
        """Hold *value*, dropping the one set longest ago when full."""
        self._data.pop(key, None)
        self._data[key] = (self._clock() + self._ttl, value)
        if len(self._data) > self._maxsize:
            del self._data[next(iter(self._data))]

    def pop(self, key: KeyT) -> ValueT | None:
        """Return what :meth:`get` does, and hold it no longer."""
        value = self.get(key)
        self._data.pop(key, None)
        return value

    def clear(self) -> None:
        """Forget every value."""
        self._data.clear()


class AsyncMemoizer[KeyT: Hashable]:
    """Fetch from cache or deduplicate inflight async requests.

    One memoizer serves calls that return different shapes, so the value type
    belongs to each ``get_or_compute`` call rather than to the instance: the
    caller gets back exactly what the coroutine it handed over returns.
    """

    def __init__(self, maxsize: int = 2000, *, ttl_seconds: float = 300) -> None:
        #: Each value in a tuple of its own, so that ``None`` is held as well.
        self._cache = TimedCache[KeyT, tuple[Any]](maxsize, ttl_seconds)
        self._inflight: dict[KeyT, asyncio.Task[Any]] = {}
        #: Every computation still running, joinable or not, for ``close``.
        self._running: set[asyncio.Task[Any]] = set()
        #: At most this many compute at once; the others wait their turn.
        self._admission = asyncio.Semaphore(32)
        self._closed = False
        self._generation = 0

    async def get_or_compute[ValueT, **P](
        self,
        key: KeyT,
        coro_func: Callable[P, Awaitable[ValueT]],
        *args: P.args,
        **kwargs: P.kwargs,
    ) -> ValueT:
        """Return the value under *key*, computed once however many ask for it."""
        if self._closed:
            raise RuntimeError("Cache is closed")
        if (cached := self._cache.get(key)) is not None:
            value: ValueT = cached[0]
            return value
        task = self._inflight.get(key)
        if task is None:
            task = asyncio.create_task(
                self._compute(key, partial(coro_func, *args, **kwargs))
            )
            task.add_done_callback(self._ended)
            self._running.add(task)
            self._inflight[key] = task
        return await asyncio.shield(task)

    async def _compute[ValueT](
        self, key: KeyT, compute: Callable[[], Awaitable[ValueT]]
    ) -> ValueT:
        generation = self._generation
        try:
            async with self._admission:
                value = await compute()
            if generation == self._generation:
                self._cache.set(key, (value,))
            return value
        finally:
            if self._inflight.get(key) is asyncio.current_task():
                del self._inflight[key]

    def _ended(self, task: asyncio.Task[Any]) -> None:
        self._running.discard(task)
        if not task.cancelled() and (failure := task.exception()) is not None:
            logger.debug("Memoized operation failed", exc_info=failure)

    def invalidate(self) -> None:
        """Invalidate cached and still-computing pre-mutation values.

        A computation already running finishes for those awaiting it, but a
        later call starts its own.
        """
        self._generation += 1
        self._cache.clear()
        self._inflight.clear()

    async def close(self) -> None:
        """Cancel and await shared computations before their client closes."""
        self._closed = True
        self.invalidate()
        tasks = tuple(self._running)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
