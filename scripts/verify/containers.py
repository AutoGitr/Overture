"""The disposable containers the media servers run in."""

lazy import asyncio
lazy import os
lazy import socket
lazy import subprocess
lazy import time
lazy from collections.abc import Awaitable, Callable
lazy from pathlib import Path

lazy import httpx2

COMPOSE = Path(__file__).with_name("compose.yaml")
SERVERS = ("jellyfin", "emby", "plex")
#: The services beside each server's own that reaching it needs.
_BESIDE = {"plex": ("plex-door",)}
#: The folders the servers are given. Docker would make a missing one as root.
_FOLDERS = ("jellyfin/data/collections", "jellyfin-cache", "media")
#: Seconds a server is given to answer, scan or stop, on a slow shared runner.
PATIENCE = 180
_POLL_SECONDS = 1


async def until[T](what: str, ready: Callable[[], Awaitable[T | None]]) -> T:
    """Ask *ready* until it returns something; an unreachable server is not ready.

    Raises:
        TimeoutError: It never did, naming *what* was waited for.
    """
    deadline = time.monotonic() + PATIENCE
    last: object = "nothing"
    while time.monotonic() < deadline:
        try:
            if (found := await ready()) is not None:
                return found
        except httpx2.TransportError as exc:
            last = repr(exc)
        await asyncio.sleep(_POLL_SECONDS)
    raise TimeoutError(f"Gave up after {PATIENCE}s waiting for {what}; last: {last}")


def free_port() -> int:
    """A port of this computer nothing listens on."""
    with socket.create_server(("127.0.0.1", 0)) as listener:
        port: int = listener.getsockname()[1]
        return port


def _docker(*arguments: str | Path, env: dict[str, str] | None = None) -> str:
    """What the Docker command answers."""
    return subprocess.run(
        ["docker", *arguments],  # ruff: ignore[start-process-with-partial-path] -- Docker from PATH, as a person runs it
        env=env,
        stdout=subprocess.PIPE,
        check=True,
        text=True,
    ).stdout


def _own_user() -> tuple[int, int]:
    """The user and group in a container whose files are this user's outside it.

    Rootless Docker runs as this user, who is root in its containers.
    """
    if "name=rootless" in _docker("info", "--format", "{{.SecurityOptions}}"):
        return 0, 0
    return os.getuid(), os.getgid()


class Containers:
    """The servers of one run, which are given *folder*."""

    def __init__(self, folder: Path, names: tuple[str, ...]) -> None:
        self.folder = folder
        self.names = names
        self._ports = {name: free_port() for name in SERVERS}
        user, group = _own_user()
        self._environment = {
            **os.environ,
            "VERIFY_FOLDER": str(folder),
            "VERIFY_USER": str(user),
            "VERIFY_GROUP": str(group),
            **{
                f"VERIFY_{name.upper()}_PORT": str(port)
                for name, port in self._ports.items()
            },
        }
        self._command = [
            *("compose", "--file", str(COMPOSE)),
            *("--project-name", f"overture-verify-{os.getpid()}"),
        ]

    def url(self, name: str) -> str:
        """The address this computer reaches server *name* at."""
        return f"http://127.0.0.1:{self._ports[name]}"

    def _compose(self, *arguments: str) -> str:
        return _docker(*self._command, *arguments, env=self._environment)

    def copy_tools(self, destination: Path) -> None:
        """Copy FFmpeg and FFprobe out of their image into *destination*."""
        self._compose("create", "--quiet-pull", "ffmpeg")
        container = self._compose("ps", "--all", "--quiet", "ffmpeg").strip()
        for tool in ("ffmpeg", "ffprobe"):
            _docker("cp", "--quiet", f"{container}:/{tool}", destination / tool)

    def up(self) -> None:
        """Start the run's servers from nothing."""
        for name in _FOLDERS:
            (self.folder / name).mkdir(parents=True, exist_ok=True)
        beside = [extra for name in self.names for extra in _BESIDE.get(name, ())]
        self._compose("up", "--detach", "--quiet-pull", *self.names, *beside)

    def stop(self, name: str) -> None:
        """Stop server *name*, which keeps its data and its address."""
        self._compose("stop", name)

    def start(self, name: str) -> None:
        """Start a stopped server again."""
        self._compose("start", name)

    def write_logs(self, folder: Path) -> None:
        """Write what each server logged into *folder*."""
        for name in self.names:
            log = self._compose("logs", "--no-color", "--no-log-prefix", name)
            (folder / f"{name}.log").write_text(log)

    def down(self) -> None:
        """Remove the containers, their network and what they wrote."""
        self._compose("down", "--volumes")
