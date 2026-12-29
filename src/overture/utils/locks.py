"""Per-key mutual exclusion for work that must not overlap on the same target."""

lazy import asyncio
lazy from collections.abc import AsyncGenerator, Hashable
lazy from contextlib import asynccontextmanager
lazy from weakref import WeakValueDictionary


class KeyedLock[KeyT: Hashable]:
    """Serialise work per key, holding no lock for a key nobody is using.

    Two downloads for the same art slot must not run at once. Waiting on the
    key parks the caller until the holder finishes, which is what an
    ``asyncio.Lock`` is for; the alternative a caller reaches for without one
    is re-queueing on a timer, which turns contention into a spin.

    Locks are created on demand and kept only by those who use them, so a
    long-running process does not accumulate one per key it has ever seen.
    A lock is not re-entrant: a task that takes a key it holds is refused,
    since waiting on itself would never end.
    """

    def __init__(self) -> None:
        """Initialize an empty lock registry."""
        self._locks = WeakValueDictionary[KeyT, asyncio.Lock]()
        self._holders: dict[KeyT, asyncio.Task[object] | None] = {}

    @asynccontextmanager
    async def acquire(self, key: KeyT) -> AsyncGenerator[None]:
        """Hold the lock for *key* for the duration of the block.

        Raises:
            RuntimeError: When the current task already holds *key*.
        """
        task = asyncio.current_task()
        if task is not None and self._holders.get(key) is task:
            raise RuntimeError(f"This task already holds the lock for {key!r}")
        lock = self._locks.setdefault(key, asyncio.Lock())
        async with lock:
            self._holders[key] = task
            try:
                yield
            finally:
                del self._holders[key]
