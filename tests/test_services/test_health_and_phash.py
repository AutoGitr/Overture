"""Focused health and pHash service tests."""

lazy import asyncio
lazy import io
lazy import threading
lazy from concurrent.futures import Executor, Future, ThreadPoolExecutor
lazy from concurrent.futures.process import BrokenProcessPool
lazy from pathlib import Path
lazy from typing import Any, override

lazy import pytest
lazy from PIL import Image, ImageDraw

lazy from overture.config import Settings
lazy from overture.domain import ServerType
lazy from overture.schemas.settings import ConnectivityStatusResponse
lazy from overture.services import health
lazy from overture.services import image_workers as workers_module
lazy from overture.services.image_workers import ImageWorkers
lazy from overture.utils import phash as phash_utils
lazy from overture.utils.errors import OvertureError
lazy from overture.utils.image import UnsupportedImageFormatError
lazy from overture.utils.phash import (
    PHASH_HEX_LENGTH,
    compute_phash_from_bytes,
    hamming_distance,
)
lazy from overture.utils.waiting import waited_on
lazy from tests.helpers.runtime_helpers import NoopProviderRegistry


def test_hamming_distance_counts_hex_bit_differences() -> None:
    assert hamming_distance("0" * PHASH_HEX_LENGTH, "0" * PHASH_HEX_LENGTH) == 0
    assert (
        hamming_distance(
            "0" * PHASH_HEX_LENGTH,
            f"{'0' * (PHASH_HEX_LENGTH - 1)}1",
        )
        == 1
    )
    # Each step is eight differing bits, any part of one counting as a step.
    assert (
        hamming_distance(
            "0" * PHASH_HEX_LENGTH,
            f"{'0' * (PHASH_HEX_LENGTH - 2)}ff",
        )
        == 1
    )
    assert (
        hamming_distance(
            "0" * PHASH_HEX_LENGTH,
            f"{'0' * (PHASH_HEX_LENGTH - 3)}1ff",
        )
        == 2
    )
    assert hamming_distance("f" * PHASH_HEX_LENGTH, "0" * PHASH_HEX_LENGTH) == 32


def test_hamming_distance_rejects_non_detailed_fingerprints() -> None:
    with pytest.raises(ValueError, match="Invalid pHash fingerprint"):
        hamming_distance("0" * (PHASH_HEX_LENGTH - 1), "0" * PHASH_HEX_LENGTH)
    with pytest.raises(ValueError, match="Invalid pHash fingerprint"):
        hamming_distance("-00000000000001", "0" * PHASH_HEX_LENGTH)
    with pytest.raises(ValueError, match="Invalid pHash fingerprint"):
        hamming_distance("g" * PHASH_HEX_LENGTH, "0" * PHASH_HEX_LENGTH)
    with pytest.raises(ValueError, match="Invalid pHash fingerprint"):
        hamming_distance("0" * (PHASH_HEX_LENGTH - 1) + " ", "0" * PHASH_HEX_LENGTH)


def test_computed_fingerprint_contains_detailed_phash() -> None:
    buffer_white = io.BytesIO()
    Image.new("RGB", (32, 32), "white").save(buffer_white, format="PNG")
    white_hash = compute_phash_from_bytes(buffer_white.getvalue())

    assert len(white_hash) == PHASH_HEX_LENGTH

    buffer_black = io.BytesIO()
    Image.new("RGB", (32, 32), "black").save(buffer_black, format="PNG")
    black_hash = compute_phash_from_bytes(buffer_black.getvalue())

    assert len(black_hash) == PHASH_HEX_LENGTH
    # Solid black and solid white differ only in DC component vs background
    assert hamming_distance(white_hash, black_hash) == 1


def test_computed_fingerprint_stabilizes_zero_dct_coefficients() -> None:
    image = Image.new("L", (64, 64))
    ImageDraw.Draw(image).rectangle((9, 4, 38, 48), fill=255)
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")

    assert compute_phash_from_bytes(buffer.getvalue()) == (
        "c1b6c1b63641c1b636413641c1b63641364136413641c1b636413641c1b63641"
    )


async def test_service_status_reports_the_media_server_and_tmdb_apart() -> None:
    class Provider:
        server_type = ServerType.EMBY

        async def test_connection(self) -> bool:
            return True

    class Tmdb:
        async def test_connection(self) -> bool:
            return False

    assert await health.get_service_status(
        NoopProviderRegistry(Provider()), Tmdb()
    ) == ConnectivityStatusResponse(media_server=True, tmdb=False)


@pytest.mark.real_process_pool
async def test_phash_pool_hashes_bytes_and_files(
    tmp_path: Path, *, app_config: Settings
) -> None:
    image_bytes = _png_bytes()
    image_path = tmp_path / "image.png"
    image_path.write_bytes(image_bytes)
    service = ImageWorkers(app_config.IMAGE_WORKERS)
    try:
        byte_hash = await service.compute_from_bytes(image_bytes)
        assert await service.compute_from_file(str(image_path)) == byte_hash
    finally:
        service.shutdown()


def test_phash_rejects_excessive_decoded_dimensions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(phash_utils, "MAX_PHASH_PIXELS", 1)
    with pytest.raises(UnsupportedImageFormatError, match="Image dimensions exceed"):
        compute_phash_from_bytes(_png_bytes())


def _png_bytes() -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (32, 32), "white").save(buffer, format="PNG")
    return buffer.getvalue()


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
    assert await service.compute_from_bytes(_png_bytes())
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
