"""Cache eviction, shared work, and cancellation contracts."""

lazy import asyncio
lazy from contextlib import suppress

lazy import pytest

lazy from overture.utils.cache import MISSING, AsyncMemoizer, LRUCache, TimedRegistry


class TestLRUCache:
    def test_cache_preserves_none_as_hit_and_evicts_oldest_key(self) -> None:
        cache: LRUCache[tuple[str], str | None] = LRUCache(maxsize=2)
        cache.set(("a",), None)
        cache.set(("b",), "bee")

        assert cache.get(("a",)) is None

        cache.set(("c",), "see")
        assert ("a",) in cache
        assert ("b",) not in cache
        assert ("c",) in cache
        assert cache.get(("b",)) is MISSING

    def test_setting_a_held_key_replaces_it_as_the_newest(self) -> None:
        cache: LRUCache[str, int] = LRUCache(maxsize=2)
        cache.set("a", 1)
        cache.set("b", 2)
        cache.set("a", 3)
        cache.set("c", 4)

        assert cache.get("a") == 3
        assert "b" not in cache


class TestTimedRegistry:
    def test_a_new_entry_drops_expired_ones_then_the_oldest(self) -> None:
        registry: TimedRegistry[str, int] = TimedRegistry(maxsize=2, ttl_seconds=10)
        registry.set("old", 1, now=0)
        registry.set("a", 2, now=20)
        assert len(registry) == 1
        registry.set("b", 3, now=21)
        registry.set("c", 4, now=22)
        assert registry.get("a", now=22) is None
        assert registry.get("b", now=22) == 3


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

    async def test_calls_that_waited_for_room_share_what_the_first_computes(
        self,
    ) -> None:
        memoizer: AsyncMemoizer[int] = AsyncMemoizer(maxsize=100)
        release = asyncio.Event()
        calls = 0

        async def busy() -> None:
            await release.wait()

        async def compute() -> str:
            nonlocal calls
            calls += 1
            await asyncio.sleep(0)
            return "shared"

        # Every slot is taken, so calls for a new key wait for one.
        blockers = [
            asyncio.create_task(memoizer.get_or_compute(number, busy))
            for number in range(32)
        ]
        await asyncio.sleep(0)
        waiting = [
            asyncio.create_task(memoizer.get_or_compute(99, compute)) for _ in range(40)
        ]
        await asyncio.sleep(0)
        release.set()

        assert await asyncio.gather(*waiting) == ["shared"] * 40
        assert calls == 1
        await asyncio.gather(*blockers)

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


async def test_a_call_that_waited_for_room_takes_what_was_cached_meanwhile() -> None:
    memoizer: AsyncMemoizer[int] = AsyncMemoizer()
    release = asyncio.Event()
    calls = 0

    async def busy() -> None:
        await release.wait()

    async def compute() -> str:
        nonlocal calls
        calls += 1
        return "shared"

    blockers = [
        asyncio.create_task(memoizer.get_or_compute(number, busy))
        for number in range(32)
    ]
    await asyncio.sleep(0)
    first = asyncio.create_task(memoizer.get_or_compute(99, compute))
    # Enough calls for other keys that the second waits until the first is done.
    others = [
        asyncio.create_task(memoizer.get_or_compute(number, compute))
        for number in range(100, 200)
    ]
    second = asyncio.create_task(memoizer.get_or_compute(99, compute))
    await asyncio.sleep(0)
    release.set()

    assert await asyncio.gather(first, second) == ["shared", "shared"]
    await asyncio.gather(*others, *blockers)
    assert calls == 101
