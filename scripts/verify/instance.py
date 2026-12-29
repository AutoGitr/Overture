"""An Overture of the checks' own, run from this checkout."""

lazy import os
lazy import subprocess
lazy import sys
lazy from pathlib import Path
lazy from typing import IO, Any

lazy import httpx2

lazy from scripts.verify.common import ApiError, Overture, refused
lazy from scripts.verify.containers import free_port, until
lazy from scripts.verify.media import SERVER_MEDIA

_STAND_INS = Path(__file__).with_name("stand_ins")
_STOP_SECONDS = 30


class OwnOverture(Overture):
    """A client of the checks' own Overture, which it may change."""

    def __init__(self, base_url: str) -> None:
        super().__init__(base_url, "")

    async def change(
        self, method: str, path: str, body: dict[str, Any] | bytes | None = None
    ) -> Any:
        """Return Overture's JSON answer to a request that changes something.

        Raises:
            ApiError: Overture refused the request.
        """
        sent: dict[str, Any] = (
            {"content": body} if isinstance(body, bytes) else {"json": body}
        )
        response = await self.send(method, path, **sent)
        if response.is_error:
            raise ApiError(f"{method} {path}: {refused(response)}")
        return response.json()

    async def sync(self, **choice: Any) -> dict[str, Any]:
        """Run a sync to its end, and return its last event."""
        before = await self._last_sync()
        await self.change("POST", "/api/sync/run", choice)

        async def finished() -> dict[str, Any] | None:
            job = await self._last_sync()
            if job is None or job["status"] in {"started", "progress"}:
                return None
            return None if before and job["run_id"] == before["run_id"] else job

        return await until("the sync to finish", finished)

    async def _last_sync(self) -> dict[str, Any] | None:
        jobs = (await self.get("/api/realtime/snapshot"))["jobs"]
        return next((job for job in jobs if job["kind"] == "sync"), None)

    async def downloads_done(self) -> None:
        """Wait until no download is queued or running."""

        async def idle() -> bool | None:
            snapshot = await self.get("/api/realtime/snapshot")
            return None if snapshot["downloads"] else True

        await until("the downloads to finish", idle)


class Instance:
    """The running Overture, which keeps everything it writes in *folder*.

    It gets none of the caller's environment, so neither their settings nor
    their servers can reach it.
    """

    def __init__(self, folder: Path, tools: Path) -> None:
        self.log = folder / "overture.log"
        self._folder = folder
        self._tools = tools
        self._port = free_port()
        self.url = f"http://127.0.0.1:{self._port}"
        self._process: subprocess.Popen[bytes] | None = None
        self._output: IO[bytes] | None = None

    def environment(
        self, servers: dict[str, tuple[str, str]], media: Path
    ) -> dict[str, str]:
        """The whole environment it runs with."""
        environment: dict[str, str] = {
            "PATH": f"{self._tools}:{os.defpath}",
            "PYTHONPATH": str(_STAND_INS),
            "HOME": str(self._folder),
            "AUTH_MODE": "none",
            "LOG_LEVEL": "debug",
            "OVERTURE_CONFIG_DIR": str(self._folder),
            "OVERTURE_CONFIG_FILE": str(self._folder / "none.env"),
            "OVERTURE_HOST": "127.0.0.1",
            "OVERTURE_PORT": str(self._port),
            "MEDIA_SERVERS": ",".join(servers),
        }
        for kind, (url, key) in servers.items():
            variable = f"MEDIA_SERVER_{kind.upper()}"
            environment |= {
                f"{variable}_TYPE": kind,
                f"{variable}_URL": url,
                f"{variable}_API_KEY": key,
                f"{variable}_PATH_MAP": f"{SERVER_MEDIA}={media}",
            }
            if kind == "jellyfin":
                environment[f"{variable}_COLLECTIONS_PATH"] = str(
                    media.parent / "jellyfin/data/collections"
                )
        return environment

    def start(self, servers: dict[str, tuple[str, str]], media: Path) -> None:
        """Start it with *servers*, each kind's address and key, the lead first."""
        self._output = self.log.open("wb")
        self._process = subprocess.Popen(
            [Path(sys.executable).with_name("overture"), "serve"],
            cwd=self._folder,
            env=self.environment(servers, media),
            stdout=self._output,
            stderr=subprocess.STDOUT,
        )

    async def ready(self) -> None:
        """Wait until it takes requests.

        Raises:
            RuntimeError: It stopped instead.
        """
        async with httpx2.AsyncClient(base_url=self.url) as client:

            async def answers() -> bool | None:
                assert self._process is not None
                if (status := self._process.poll()) is not None:
                    raise RuntimeError(f"Overture stopped with status {status}")
                return True if (await client.get("/api/ready")).is_success else None

            await until("Overture to start", answers)

    def stop(self) -> None:
        """Stop it, if it runs."""
        if self._process is not None:
            self._process.terminate()
            self._process.wait(_STOP_SECONDS)
        if self._output is not None:
            self._output.close()
