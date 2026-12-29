"""Cache eviction, shared work, and cancellation contracts."""

lazy import asyncio
lazy from contextlib import suppress

lazy import pytest

lazy from overture.utils.cache import AsyncMemoizer, TimedCache


class TestTimedCache:
    def test_the_value_set_longest_ago_makes_room(self) -> None:
        cache: TimedCache[str, int] = TimedCache(maxsize=2)
        cache.set("a", 1)
        cache.set("b", 2)
        cache.set("a", 3)
        cache.set("c", 4)

        assert [cache.get(key) for key in "abc"] == [3, None, 4]

    def test_a_value_is_held_for_its_time_and_popped_once(self) -> None:
        now = 0.0
        cache: TimedCache[str, int] = TimedCache(2, 10, clock=lambda: now)
        cache.set("a", 1)
        cache.set("b", 2)

        now = 9.9
        assert (cache.get("a"), cache.pop("a"), cache.pop("a")) == (1, 1, None)
        now = 10
        assert (cache.get("b"), cache.pop("b")) == (None, None)


class TestAsyncMemoizer:
    async def test_deduplicates_inflight_work_and_caches_none(self) -> None:
        memoizer: AsyncMemoizer[tuple[str]] = AsyncMemoizer(maxsize=10)
        calls = 0

        async def compute() -> None:
            nonlocal calls
            calls += 1
            await asyncio.sleep(0)

        first, second = await asyncio.gather(
            memoizer.get_or_compute(("key",), compute),
            memoizer.get_or_compute(("key",), compute),
        )
        third = await memoizer.get_or_compute(("key",), compute)

        assert first is None
        assert second is None
        assert third is None
        assert calls == 1

    async def test_a_call_after_invalidating_reads_what_the_change_left(self) -> None:
        memoizer: AsyncMemoizer[tuple[str]] = AsyncMemoizer(maxsize=10)
        state = "before"
        started = asyncio.Event()
        release = asyncio.Event()

        async def compute() -> str:
            read = state
            started.set()
            await release.wait()
            return read

        earlier = asyncio.create_task(memoizer.get_or_compute(("key",), compute))
        await started.wait()
        state = "after"
        memoizer.invalidate()
        later = asyncio.create_task(memoizer.get_or_compute(("key",), compute))
        await asyncio.sleep(0)
        release.set()

        assert (await earlier, await later) == ("before", "after")
        assert await memoizer.get_or_compute(("key",), compute) == "after"

    async def test_closing_cancels_work_an_invalidation_left_running(self) -> None:
        memoizer: AsyncMemoizer[tuple[str]] = AsyncMemoizer(maxsize=10)
        started = asyncio.Event()

        async def compute() -> None:
            started.set()
            await asyncio.Event().wait()

        waiter = asyncio.create_task(memoizer.get_or_compute(("key",), compute))
        await started.wait()
        memoizer.invalidate()
        await memoizer.close()

        with pytest.raises(asyncio.CancelledError):
            await waiter

    async def test_failed_inflight_task_can_retry(self) -> None:
        memoizer: AsyncMemoizer[tuple[str]] = AsyncMemoizer(maxsize=10)
        calls = 0

        async def compute() -> str:
            nonlocal calls
            calls += 1
            if calls == 1:
                raise RuntimeError("temporary")
            return "ok"

        with pytest.raises(RuntimeError):
            await memoizer.get_or_compute(("key",), compute)

        assert await memoizer.get_or_compute(("key",), compute) == "ok"
        assert calls == 2

    async def test_cancelled_waiter_does_not_cancel_shared_work(self) -> None:
        memoizer: AsyncMemoizer[tuple[str]] = AsyncMemoizer(maxsize=10)
        started = asyncio.Event()
        release = asyncio.Event()
        calls = 0

        async def compute() -> str:
            nonlocal calls
            calls += 1
            started.set()
            await release.wait()
            return "ok"

        cancelled = asyncio.create_task(memoizer.get_or_compute(("key",), compute))
        await started.wait()
        survivor = asyncio.create_task(memoizer.get_or_compute(("key",), compute))
        cancelled.cancel()
        with suppress(asyncio.CancelledError):
            await cancelled

        release.set()
        assert await survivor == "ok"
        assert await memoizer.get_or_compute(("key",), compute) == "ok"
        assert calls == 1

    async def test_closing_survives_work_that_fails_as_it_is_cancelled(self) -> None:
        memoizer: AsyncMemoizer[str] = AsyncMemoizer()
        started = asyncio.Event()

        async def compute() -> None:
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                raise RuntimeError("cleanup failed")

        waiter = asyncio.create_task(memoizer.get_or_compute("key", compute))
        await started.wait()
        await memoizer.close()

        with pytest.raises(RuntimeError, match="cleanup failed"):
            await waiter
