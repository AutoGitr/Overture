"""Check a running Overture from beside it: it serves, signs in and keeps settings."""

lazy import argparse
lazy import re
lazy import subprocess
lazy import tempfile
lazy from pathlib import Path

lazy import httpx2
lazy from websockets.sync.client import connect
lazy from websockets.typing import Origin

lazy from overture.config import PORT

ADDRESS = f"127.0.0.1:{PORT}"


def encode_theme() -> None:
    """Encode a second of MP3, as storing a theme does."""
    with tempfile.TemporaryDirectory() as directory:
        audio = Path(directory, "theme.mp3")
        source = ["-f", "lavfi", "-i", "sine=duration=1", "-c:a", "libmp3lame"]
        subprocess.run(["ffmpeg", "-v", "error", *source, audio], check=True)  # ruff: ignore[start-process-with-partial-path] -- FFmpeg from PATH, as Overture runs it
        assert audio.stat().st_size


def refuse_errors(response: httpx2.Response) -> None:
    """Fail on any answer but a success."""
    response.raise_for_status()


def main() -> None:
    """Sign in to the running server and check what it answers."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--expected-tab", default="art_and_themes")
    parser.add_argument("--expected-version", help="the version it must report")
    parser.add_argument("--set-tab", help="a setting to save for the next check")
    args = parser.parse_args()

    encode_theme()
    with httpx2.Client(
        base_url=f"http://{ADDRESS}",
        timeout=10,
        event_hooks={"response": [refuse_errors]},
    ) as client:
        module = re.search(r'src="(/assets/[^"\s]+\.js)"', client.get("/").text)
        assert module, "The page names no application module"
        assert client.get(module.group(1)).content
        assert client.get("/api/ready").json()["status"] == "ready"
        version = client.get("/api/health").json()["version"]
        assert args.expected_version in {None, version}, version

        client.post("/api/auth/login", json={"password": "smoke-password-long"})
        assert client.get("/api/settings").json()["workflow"] == args.expected_tab
        cookies = "; ".join(f"{name}={value}" for name, value in client.cookies.items())
        with connect(
            f"ws://{ADDRESS}/ws",
            origin=Origin(f"http://{ADDRESS}"),
            additional_headers={"Cookie": cookies},
        ) as websocket:
            assert "realtime.snapshot" in str(websocket.recv(timeout=10))

        if args.set_tab:
            client.put(
                "/api/settings",
                json={"workflow": args.set_tab},
                headers={"X-CSRF-Token": client.cookies["overture_csrf"]},
            )


if __name__ == "__main__":
    main()
