"""The processes that compute image fingerprints."""

lazy import asyncio
lazy import threading
lazy from concurrent.futures import Executor, Future, ThreadPoolExecutor
lazy from concurrent.futures.process import BrokenProcessPool
lazy from pathlib import Path
lazy from typing import Any, override

lazy import pytest

lazy from overture.config import Settings
lazy from overture.services import image_workers as workers_module
lazy from overture.services.image_workers import ImageWorkers
lazy from overture.utils.errors import OvertureError
lazy from overture.utils.phash import (
    PHASH_HEX_LENGTH,
    compute_phash_from_bytes,
)
lazy from overture.utils.waiting import waited_on
lazy from tests.helpers.factories import jpeg


@pytest.mark.real_process_pool
async def test_phash_pool_hashes_bytes_and_files(
    tmp_path: Path, *, app_config: Settings
) -> None:
    image_bytes = jpeg()
    image_path = tmp_path / "image.png"
    image_path.write_bytes(image_bytes)
    service = ImageWorkers(app_config.IMAGE_WORKERS)
    try:
        byte_hash = await service.compute_from_bytes(image_bytes)
        assert await service.compute_from_file(image_path) == byte_hash
    finally:
        service.shutdown()


@pytest.mark.parametrize("error", [KeyboardInterrupt, SystemExit])
async def test_image_workers_recover_from_worker_control_flow(
    error: type[BaseException], monkeypatch: pytest.MonkeyPatch, *, app_config: Settings
) -> None:
    executor = ThreadPoolExecutor(max_workers=1)
    service = ImageWorkers(app_config.IMAGE_WORKERS, executor=executor)

    def crashing_func(_bytes: bytes) -> str:
        raise error("Worker interrupted")

    monkeypatch.setattr(workers_module, "compute_phash_from_bytes", crashing_func)

    with pytest.raises(OvertureError, match="Image worker operation interrupted"):
        await service.compute_from_bytes(b"dummy")

    monkeypatch.setattr(
        workers_module, "compute_phash_from_bytes", compute_phash_from_bytes
    )
    assert await service.compute_from_bytes(jpeg())
    service.shutdown()


def _blocking_hash(
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[list[bytes], threading.Event, threading.Event]:
    """Hash in order, holding the image ``first`` until released."""
    hashed: list[bytes] = []
    started, release = threading.Event(), threading.Event()

    def hash_bytes(data: bytes) -> str:
        if data == b"first":
            started.set()
            release.wait(5)
        hashed.append(data)
        return "0" * PHASH_HEX_LENGTH

    monkeypatch.setattr(workers_module, "compute_phash_from_bytes", hash_bytes)
    return hashed, started, release


async def test_waited_on_image_work_goes_before_queued_background_work(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    hashed, started, release = _blocking_hash(monkeypatch)
    service = ImageWorkers(1, executor=ThreadPoolExecutor(max_workers=1))

    async def page() -> str:
        with waited_on():
            return await service.compute_from_bytes(b"page")

    first = asyncio.create_task(service.compute_from_bytes(b"first"))
    await asyncio.to_thread(started.wait, 5)
    run = [
        asyncio.create_task(service.compute_from_bytes(f"run {n}".encode()))
        for n in range(3)
    ]
    await asyncio.sleep(0)
    shown = asyncio.create_task(page())
    await asyncio.sleep(0)
    release.set()
    await asyncio.gather(first, *run, shown)
    service.shutdown()

    assert hashed == [b"first", b"page", b"run 0", b"run 1", b"run 2"]


async def test_cancelled_image_work_leaves_its_slot_to_the_next(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    hashed, started, release = _blocking_hash(monkeypatch)
    service = ImageWorkers(1, executor=ThreadPoolExecutor(max_workers=1))

    first = asyncio.create_task(service.compute_from_bytes(b"first"))
    await asyncio.to_thread(started.wait, 5)
    dropped = asyncio.create_task(service.compute_from_bytes(b"dropped"))
    kept = asyncio.create_task(service.compute_from_bytes(b"kept"))
    await asyncio.sleep(0)
    dropped.cancel()
    release.set()
    await asyncio.gather(first, kept)
    assert await asyncio.wait_for(service.compute_from_bytes(b"after"), 5)
    service.shutdown()

    assert dropped.cancelled()
    assert hashed == [b"first", b"kept", b"after"]


async def test_a_slot_handed_to_work_just_cancelled_goes_to_the_next(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service = ImageWorkers(1, executor=ThreadPoolExecutor(max_workers=1))
    release = asyncio.Event()
    ran: list[bytes] = []

    async def run(_function: object, image: bytes) -> str:
        ran.append(image)
        await release.wait()
        if image == b"first":
            # Before the next in line wakes with the slot this frees.
            asyncio.get_running_loop().call_soon(dropped.cancel)
        return "hash"

    monkeypatch.setattr(service, "_run", run)
    first = asyncio.create_task(service.compute_from_bytes(b"first"))
    await asyncio.sleep(0)
    dropped = asyncio.create_task(service.compute_from_bytes(b"dropped"))
    kept = asyncio.create_task(service.compute_from_bytes(b"kept"))
    await asyncio.sleep(0)
    release.set()
    await asyncio.wait_for(asyncio.gather(first, kept), 5)
    service.shutdown()

    assert dropped.cancelled()
    assert ran == [b"first", b"kept"]


class BrokenPool(Executor):
    """A pool whose processes all died, whose cleanup can fail as well."""

    def __init__(self, size: int, cleanup: Exception | None = None) -> None:
        self._size = size
        self._cleanup = cleanup
        self.full = asyncio.Event()
        self.lost: list[Future[Any]] = []
        self.shutdowns = 0

    @override
    def submit(self, fn: Any, /, *args: Any, **kwargs: Any) -> Future[Any]:
        self.lost.append(Future())
        if len(self.lost) == self._size:
            self.full.set()
        return self.lost[-1]

    def die(self) -> None:
        for work in self.lost:
            work.set_exception(BrokenProcessPool("A process died"))

    @override
    def shutdown(self, wait: bool = True, *, cancel_futures: bool = False) -> None:
        self.shutdowns += 1
        cleanup, self._cleanup = self._cleanup, None
        if cleanup is not None:
            raise cleanup


async def test_a_broken_pool_is_retired_once_for_all_the_work_it_lost() -> None:
    pool = BrokenPool(2)
    service = ImageWorkers(2, executor=pool)

    work = asyncio.gather(
        service.compute_from_bytes(b"one"),
        service.compute_from_bytes(b"two"),
        return_exceptions=True,
    )
    await pool.full.wait()
    pool.die()
    lost = await work

    assert [str(error) for error in lost] == ["Image worker failed"] * 2
    assert pool.shutdowns == 1
    assert service.healthy


async def test_a_pool_that_cannot_be_cleaned_up_ends_image_work() -> None:
    pool = BrokenPool(1, OSError("cannot kill"))
    service = ImageWorkers(1, executor=pool)
    work = asyncio.create_task(service.compute_from_bytes(b"image"))
    await pool.full.wait()
    pool.die()

    with pytest.raises(OSError, match="cannot kill"):
        await work

    assert not service.healthy
    with pytest.raises(OvertureError, match="unavailable"):
        await service.compute_from_bytes(b"image")


async def test_closing_cancels_the_work_still_running(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service = ImageWorkers(1, executor=ThreadPoolExecutor(max_workers=1))
    started = asyncio.Event()

    async def run(*_args: object) -> str:
        started.set()
        await asyncio.Event().wait()
        return "never"

    monkeypatch.setattr(service, "_run", run)
    work = asyncio.create_task(service.compute_from_bytes(b"image"))
    await started.wait()

    await asyncio.wait_for(service.close(), 5)

    with pytest.raises(asyncio.CancelledError):
        await work
