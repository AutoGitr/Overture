"""Owned subprocess execution with bounded pipes and process-tree cleanup."""

lazy import asyncio
lazy import contextlib
lazy import logging
lazy import os
lazy import signal
lazy from collections.abc import Awaitable, Callable, Sequence
lazy from dataclasses import dataclass

lazy from overture.utils.errors import OvertureError
lazy from overture.utils.threads import finish

logger = logging.getLogger(__name__)
_MAX_OUTPUT = 4 * 1024 * 1024
_MAX_LINE = 1024 * 1024
_TAIL_BYTES = 16 * 1024
#: The variables a process Overture starts is given: where programs, homes and
#: temporary files are, language and zone, proxies and certificate stores, and how
#: Python starts. Everything else, such as API keys and the password hash, stays
#: out of reach of programs that fetch from the internet and of the scripts they
#: run.
_CHILD_VARIABLES = frozenset(
    {
        "PATH",
        "HOME",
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
    }
)


def child_environment() -> dict[str, str]:
    """Return the part of Overture's environment a process it starts is given."""
    # A proxy's variables are read in either case.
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


async def _terminate(proc: asyncio.subprocess.Process) -> None:
    """Kill the process and everything it started, and wait until it is gone."""
    with contextlib.suppress(ProcessLookupError):
        os.killpg(proc.pid, signal.SIGKILL)
    await proc.wait()


async def _read(
    stream: asyncio.StreamReader,
    keep: Callable[[bytes], None],
    on_line: Callable[[str], Awaitable[None]] | None,
) -> None:
    """Hand *stream* to *keep* until it ends, by the line when *on_line* wants it."""
    while True:
        try:
            chunk = await (stream.readline() if on_line else stream.read(_MAX_LINE))
        except ValueError as exc:
            raise OvertureError("Subprocess output line exceeds safety limit") from exc
        if not chunk:
            return
        keep(chunk)
        if on_line:
            try:
                await on_line(chunk.decode(errors="replace").strip())
            except Exception:
                logger.exception("Subprocess progress delivery failed")


async def run_process(
    args: Sequence[str],
    *,
    deadline: float,
    on_line: Callable[[str], Awaitable[None]] | None = None,
) -> ProcessResult:
    """Run a program to its end, and leave nothing it started behind.

    With *on_line*, each line it writes goes there as it comes, and the result
    holds no output.

    Raises:
        TimeoutError: When it is not done within *deadline* seconds.
        OvertureError: When it writes more than Overture is ready to hold.
    """
    output = bytearray()
    tail = bytearray()

    def keep_output(chunk: bytes) -> None:
        if on_line is None:
            output.extend(chunk)
        if len(output) > _MAX_OUTPUT:
            raise OvertureError("Subprocess output exceeds safety limit")

    def keep_tail(chunk: bytes) -> None:
        tail.extend(chunk)
        del tail[:-_TAIL_BYTES]

    proc = await asyncio.create_subprocess_exec(
        *args,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        limit=_MAX_LINE,
        env=child_environment(),
        start_new_session=True,
    )
    readers = [
        asyncio.create_task(_read(stream, keep, on_line))
        for stream, keep in ((proc.stdout, keep_output), (proc.stderr, keep_tail))
        if stream is not None
    ]
    try:
        async with asyncio.timeout(deadline):
            await asyncio.gather(*readers)
            code = await proc.wait()
    finally:
        for reader in readers:
            reader.cancel()
        await finish(_terminate(proc))
    return ProcessResult(code, output.take_bytes(), tail.decode(errors="replace"))
