"""Stands in for yt-dlp: every video is half a minute of one tone.

The checks run Overture with this folder on ``PYTHONPATH``, so sending a theme
to a media server needs no YouTube.
"""

lazy import argparse
lazy import subprocess
lazy from pathlib import Path

#: Within the default limits of a theme's duration.
SECONDS = 30


def main() -> None:
    """Describe the video and write its audio where Overture asks for it."""
    parser = argparse.ArgumentParser()
    parser.add_argument("-P", dest="folder", type=Path, required=True)
    folder: Path = parser.parse_known_args()[0].folder
    print(f'[video]{{"title": "A tone", "duration": {SECONDS}}}', flush=True)
    tone = ["-f", "lavfi", "-i", f"sine=frequency=440:duration={SECONDS}"]
    subprocess.run(
        ["ffmpeg", "-v", "error", *tone, str(folder / "audio.flac")],  # ruff: ignore[start-process-with-partial-path] -- FFmpeg from PATH, as Overture runs it
        check=True,
    )


if __name__ == "__main__":
    main()
