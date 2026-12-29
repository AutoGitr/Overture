"""How long a test waits for what must happen, and for what must not."""

lazy import asyncio
lazy from collections.abc import Coroutine
lazy from typing import Any

lazy from overture.utils.locks import KeyedLock

#: Seconds a test waits on an event or task that its own setup guarantees.
#: Reaching it means a hang, never slowness: the waits take milliseconds, and
#: the margin covers a CI runner that stalls under parallel workers and
#: coverage.
HANG_GUARD = 5


async def waits_for[T](
    locks: KeyedLock[int | str], key: int | str, change: Coroutine[Any, Any, T]
) -> T:
    """Return what *change* does, which must not finish while *key* is held."""
    async with locks.acquire(key):
        changing = asyncio.create_task(change)
        done, _ = await asyncio.wait({changing}, timeout=0.2)
        assert not done, [task.exception() or task.result() for task in done]
    async with asyncio.timeout(HANG_GUARD):
        return await changing
