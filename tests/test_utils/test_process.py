"""Running programs: bounded output, clean-up after them, their environment."""

lazy import asyncio
lazy import json
lazy import os
lazy import signal
lazy import sys
lazy from collections.abc import Callable
lazy from pathlib import Path
lazy from unittest.mock import Mock

lazy import pytest
lazy import uvloop

lazy from overture.services import image_workers
lazy from overture.utils import process
lazy from overture.utils.errors import OvertureError
lazy from overture.utils.process import ProcessResult, run_process

type LoopFactory = Callable[[], asyncio.AbstractEventLoop]


@pytest.fixture(
    params=[asyncio.new_event_loop, uvloop.new_event_loop], ids=["asyncio", "uvloop"]
)
def loop_factory(request: pytest.FixtureRequest) -> LoopFactory:
    """The event loop of the standard library, and the one Overture is served with."""
    return request.param


def _python(code: str) -> list[str]:
    return [sys.executable, "-c", code]


def _touching(marker: Path, *, after: float) -> str:
    return (
        f"import pathlib, time; time.sleep({after}); "
        f"pathlib.Path({str(marker)!r}).touch(); time.sleep(20)"
    )


async def test_output_comes_whole_and_errors_as_a_bounded_tail(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(process, "_TAIL_BYTES", 8)
    code = """if True:
        import sys
        sys.stdout.write("x" * 200_000)
        sys.stderr.buffer.write(b"y" * 200_000 + b"d-error\\xff")
        sys.exit(3)
    """

    result = await run_process(_python(code), deadline=10)

    assert result == ProcessResult(3, b"x" * 200_000, "d-error\ufffd")


async def test_each_line_is_delivered_though_deliveries_fail() -> None:
    lines: list[str] = []

    async def on_line(line: str) -> None:
        lines.append(line)
        raise ValueError("progress unavailable")

    result = await run_process(
        _python("print(' 10% '); print('20%')"), deadline=10, on_line=on_line
    )

    assert (result, lines) == (ProcessResult(0, b"", ""), ["10%", "20%"])


@pytest.mark.parametrize(
    ("by_line", "message"), [(False, "output exceeds"), (True, "line exceeds")]
)
async def test_too_much_output_ends_the_program(
    monkeypatch: pytest.MonkeyPatch, by_line: bool, message: str
) -> None:
    monkeypatch.setattr(process, "_MAX_OUTPUT", 4)
    monkeypatch.setattr(process, "_MAX_LINE", 4)
    code = "import time; print('12345678901', flush=True); time.sleep(20)"

    async def on_line(_line: str) -> None:
        """Take the line."""

    async with asyncio.timeout(10):
        with pytest.raises(OvertureError, match=message):
            await run_process(
                _python(code), deadline=20, on_line=on_line if by_line else None
            )


def test_a_program_over_its_deadline_ends_with_what_it_started(
    tmp_path: Path, loop_factory: LoopFactory
) -> None:
    marker = tmp_path / "survived"
    child = _touching(marker, after=0.6)
    parent = (
        "import subprocess, sys, time; "
        f"subprocess.Popen([sys.executable, '-c', {child!r}]); time.sleep(20)"
    )

    async def scenario() -> None:
        with pytest.raises(TimeoutError):
            await run_process(_python(parent), deadline=0.25)
        await asyncio.sleep(0.5)

    with asyncio.Runner(loop_factory=loop_factory) as runner:
        runner.run(scenario())

    assert not marker.exists()


async def test_what_a_finished_program_started_ends_too(tmp_path: Path) -> None:
    marker = tmp_path / "survived"
    child = _touching(marker, after=0.2)
    parent = (
        f"import subprocess, sys; subprocess.Popen([sys.executable, '-c', {child!r}],"
        " stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)"
    )

    result = await run_process(_python(parent), deadline=10)
    await asyncio.sleep(0.35)

    assert result.returncode == 0
    assert not marker.exists()


@pytest.mark.parametrize("passes", [1, 200])
def test_cancelling_ends_the_program_while_it_starts_and_while_it_runs(
    tmp_path: Path, loop_factory: LoopFactory, passes: int
) -> None:
    marker = tmp_path / "survived"

    async def scenario() -> None:
        running = asyncio.create_task(
            run_process(_python(_touching(marker, after=0.3)), deadline=20)
        )
        for _ in range(passes):
            await asyncio.sleep(0)
        running.cancel()
        with pytest.raises(asyncio.CancelledError):
            await running
        assert asyncio.all_tasks() == {asyncio.current_task()}
        await asyncio.sleep(0.5)

    with asyncio.Runner(loop_factory=loop_factory) as runner:
        runner.run(scenario())

    assert not marker.exists()


async def test_a_program_is_given_no_secret_from_the_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    given = {"PATH": "/usr/bin", "https_proxy": "http://proxy:3128", "LC_ALL": "C"}
    secrets = {"TMDB_API_KEY": "secret", "MEDIA_SERVER_PLEX_API_KEY": "secret"}
    for name, value in (given | secrets).items():
        monkeypatch.setenv(name, value)

    result = await run_process(
        _python("import json, os; print(json.dumps(dict(os.environ)))"), deadline=10
    )

    seen = json.loads(result.stdout)
    assert given.items() <= seen.items()
    assert not secrets.keys() & seen.keys()


def test_an_image_worker_keeps_no_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    environ = {"PATH": "/usr/bin", "OIDC_CLIENT_SECRET": "secret"}
    monkeypatch.setattr(os, "environ", environ)
    monkeypatch.setattr(signal, "signal", Mock())

    image_workers.init_worker()

    assert environ == {"PATH": "/usr/bin"}
