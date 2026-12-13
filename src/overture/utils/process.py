"""Owned subprocess execution with bounded pipes and process-tree cleanup."""

lazy import asyncio
lazy import contextlib
lazy import logging
lazy import os
lazy import signal
lazy from collections.abc import Awaitable, Callable, Sequence
lazy from dataclasses import dataclass

lazy from overture.utils.errors import OvertureError
lazy from overture.utils.windows_job import WindowsJob

logger = logging.getLogger(__name__)
#: ffprobe and audio fingerprint processes at once; they are CPU bound.
PROBE_SLOTS = asyncio.Semaphore(os.process_cpu_count() or 2)
_MAX_OUTPUT = 4 * 1024 * 1024
_MAX_LINE = 1024 * 1024
_TAIL_BYTES = 16 * 1024
_CREATE_SUSPENDED = 0x4
#: The variables a process Overture starts is given: where programs, homes and
#: temporary files are, language and zone, proxies and certificate stores, how
#: Python starts, and what Windows needs. Everything else, such as API keys and
#: the password hash, stays out of reach of programs that fetch from the
#: internet and of the scripts they run.
_CHILD_VARIABLES = frozenset(
    {
        "PATH",
        "PATHEXT",
        "HOME",
        "USERPROFILE",
        "TMPDIR",
        "TEMP",
        "TMP",
        "LANG",
        "LANGUAGE",
        "TZ",
        "XDG_CACHE_HOME",
        "DENO_DIR",
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "ALL_PROXY",
        "NO_PROXY",
        "SSL_CERT_FILE",
        "SSL_CERT_DIR",
        "REQUESTS_CA_BUNDLE",
        "CURL_CA_BUNDLE",
        "PYTHONHOME",
        "PYTHONPATH",
        "PYTHONNOUSERSITE",
        "PYTHONSAFEPATH",
        "PYTHONDONTWRITEBYTECODE",
        "PYTHONUNBUFFERED",
        "SYSTEMROOT",
        "WINDIR",
        "COMSPEC",
        "APPDATA",
        "LOCALAPPDATA",
        "PROGRAMDATA",
    }
)


def child_environment() -> dict[str, str]:
    """Return the part of Overture's environment a process it starts is given."""
    # Windows names its variables in any case, and so may a proxy's.
    return {
        name: value
        for name, value in os.environ.items()
        if name.upper() in _CHILD_VARIABLES or name.startswith("LC_")
    }


@dataclass(frozen=True, slots=True)
class ProcessResult:
    """What a finished subprocess returned.

    Attributes:
        returncode: The process's exit status.
        stdout: Everything it wrote to standard output.
        error_tail: The end of what it wrote to standard error.
    """

    returncode: int
    stdout: bytes
    error_tail: str


async def _terminate(proc: asyncio.subprocess.Process, job: WindowsJob | None) -> None:
    if os.name == "nt":
        if job is not None:
            job.close()
        elif proc.returncode is None:
            killer = await asyncio.create_subprocess_exec(
                "taskkill",
                "/PID",
                str(proc.pid),
                "/T",
                "/F",
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
                env=child_environment(),
            )
            await killer.wait()
    else:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(proc.pid, signal.SIGKILL)
    if proc.returncode is None:
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
    await proc.wait()


async def _read(
    stream: asyncio.StreamReader | None,
    *,
    output: bytearray | None,
    tail: bytearray | None,
    progress: asyncio.Queue[str] | None,
) -> None:
    if stream is None:
        raise OSError("Subprocess output pipe unavailable")
    pending: bytearray = bytearray()
    while chunk := await stream.read(64 * 1024):
        if tail is not None:
            tail.extend(chunk)
            del tail[:-_TAIL_BYTES]
        if output is not None:
            if len(output) + len(chunk) > _MAX_OUTPUT:
                raise OvertureError("Subprocess output exceeds safety limit")
            output.extend(chunk)
        if progress is not None:
            pending.extend(chunk)
            while b"\n" in pending:
                boundary = pending.index(b"\n")
                line = pending.take_bytes(boundary + 1)[:-1]
                if len(line) > _MAX_LINE:
                    raise OvertureError("Subprocess output line exceeds safety limit")
                if progress.full():
                    progress.get_nowait()
                progress.put_nowait(line.decode(errors="replace").strip())
            if len(pending) > _MAX_LINE:
                raise OvertureError("Subprocess output line exceeds safety limit")


async def _report(
    progress: asyncio.Queue[str], on_line: Callable[[str], Awaitable[None]] | None
) -> None:
    while True:
        line = await progress.get()
        if on_line is not None:
            try:
                await on_line(line)
            except Exception:
                logger.exception("Subprocess progress delivery failed")


async def _spawn_owned(
    args: Sequence[str],
) -> tuple[asyncio.subprocess.Process, bool]:
    """Finish process acquisition even if its requester is cancelled."""
    spawn = asyncio.create_task(
        asyncio.create_subprocess_exec(
            *args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=child_environment(),
            start_new_session=os.name != "nt",
            creationflags=_CREATE_SUSPENDED if os.name == "nt" else 0,
        )
    )
    cancelled = False
    while not spawn.done():
        try:
            await asyncio.shield(spawn)
        except asyncio.CancelledError:
            cancelled = True
    return spawn.result(), cancelled


async def _finish_owned(
    proc: asyncio.subprocess.Process,
    job: WindowsJob | None,
    readers: list[asyncio.Task[None]],
    reporter: asyncio.Task[None] | None,
    primary: BaseException | None,
) -> None:
    cleanup = asyncio.create_task(_terminate(proc, job))
    cancelled = False
    try:
        while not cleanup.done():
            try:
                await asyncio.shield(cleanup)
            except asyncio.CancelledError:
                cancelled = True
        cleanup.result()
    except Exception:
        if primary is None:
            raise
        logger.exception("Subprocess cleanup failed after operation error")
    finally:
        if reporter is not None:
            reporter.cancel()
        for reader in readers:
            reader.cancel()
        for task in [*readers, *([reporter] if reporter is not None else [])]:
            try:
                await task
            except asyncio.CancelledError:
                pass
            except Exception:
                logger.debug("Subprocess reader failed", exc_info=True)
    if cancelled and primary is None:
        raise asyncio.CancelledError


async def run_process(
    args: Sequence[str],
    *,
    deadline: float,
    on_line: Callable[[str], Awaitable[None]] | None = None,
    capture: bool = True,
) -> ProcessResult:
    """Drain both pipes independently of optional, coalesced progress delivery."""
    proc, cancelled = await _spawn_owned(args)
    job: WindowsJob | None = None
    output = bytearray()
    tail = bytearray()
    progress: asyncio.Queue[str] = asyncio.Queue(1)
    reporter: asyncio.Task[None] | None = None
    readers: list[asyncio.Task[None]] = []
    primary: BaseException | None = None
    try:
        if os.name == "nt":
            job = WindowsJob(proc.pid)
        if cancelled:
            raise asyncio.CancelledError  # ruff: ignore[raise-within-try] -- the cancellation the spawn held back, raised where the process is cleaned up
        reporter = asyncio.create_task(_report(progress, on_line))
        readers = [
            asyncio.create_task(
                _read(
                    proc.stdout,
                    output=output if capture else None,
                    tail=None,
                    progress=progress if on_line else None,
                )
            ),
            asyncio.create_task(
                _read(
                    proc.stderr,
                    output=None,
                    tail=tail,
                    progress=progress if on_line else None,
                )
            ),
        ]
        async with asyncio.timeout(deadline):
            await asyncio.gather(*readers)
            code = await proc.wait()
        return ProcessResult(code, output.take_bytes(), tail.decode(errors="replace"))
    except BaseException as exc:
        primary = exc
        raise
    finally:
        await _finish_owned(proc, job, readers, reporter, primary)
