"""Reading, fetching and hashing theme audio with ffprobe and ffmpeg."""

lazy import asyncio
lazy import json
lazy from pathlib import Path

lazy import httpx2
lazy import pytest

lazy from overture.utils import audio
lazy from overture.utils.errors import UpstreamError
lazy from overture.utils.process import ProcessResult


def _answer(
    monkeypatch: pytest.MonkeyPatch, returncode: int, stdout: bytes
) -> list[list[str]]:
    """Answer each command run; returns the commands."""
    commands: list[list[str]] = []

    async def run(args: list[str], **_kwargs: object) -> ProcessResult:
        commands.append(args)
        return ProcessResult(returncode, stdout, "")

    monkeypatch.setattr(audio, "run_process", run)
    return commands


def _serving(content: bytes) -> httpx2.AsyncClient:
    return httpx2.AsyncClient(
        transport=httpx2.MockTransport(
            lambda _request: httpx2.Response(200, content=content)
        )
    )


async def test_ffprobe_duration_reads_positive_json_duration(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _answer(monkeypatch, 0, b'{"format":{"duration":"12.5"}}')

    assert await audio.ffprobe_duration(tmp_path / "theme.mp3") == pytest.approx(12.5)


async def test_ffprobe_duration_returns_none_on_probe_failure(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _answer(monkeypatch, 1, b"")

    assert await audio.ffprobe_duration(tmp_path / "theme.mp3") is None


@pytest.mark.parametrize(
    ("tags", "expected"),
    [
        (
            {"comment": "overture:youtube_id=dQw4w9WgXcQ"},
            ("dQw4w9WgXcQ", "embedded_id"),
        ),
        ({"youtube_id": "bMt47exzvyg"}, ("bMt47exzvyg", "embedded_id")),
        (
            {
                "purl": "https://www.youtube.com/watch?v=UuPb1J_RCJM",
                "comment": "https://www.youtube.com/watch?v=UuPb1J_RCJM",
            },
            ("UuPb1J_RCJM", "source_url"),
        ),
        (
            {
                "purl": "https://www.youtube.com/watch?v=hXVsOWrU6Ws",
                "comment": "https://www.youtube.com/watch?v=hXVsOWrU6Ws",
            },
            ("hXVsOWrU6Ws", "source_url"),
        ),
        (
            {"description": "https://youtu.be/dQw4w9WgXcQ"},
            ("dQw4w9WgXcQ", "metadata_url"),
        ),
        (
            {
                "description": "https://youtu.be/bMt47exzvyg",
                "purl": "https://youtu.be/dQw4w9WgXcQ",
            },
            ("dQw4w9WgXcQ", "source_url"),
        ),
        (
            {"youtube_id": "dQw4w9WgXcQ", "purl": "https://youtu.be/dQw4w9WgXcQ"},
            ("dQw4w9WgXcQ", "embedded_id"),
        ),
        ({"comment": "dQw4w9WgXcQ"}, None),
        ({"description": "dQw4w9WgXcQ", "pcommon": "bMt47exzvyg"}, None),
        ({"comment": "Just some random track"}, None),
        (
            {
                "comment": "overture:youtube_id=dQw4w9WgXcQ",
                "purl": "https://youtu.be/bMt47exzvyg",
            },
            None,
        ),
        ({"youtube_id": "dQw4w9WgXcQ", "overture_youtube_id": "bMt47exzvyg"}, None),
        (
            {
                "purl": "https://youtu.be/dQw4w9WgXcQ",
                "comment": "https://youtu.be/bMt47exzvyg",
            },
            None,
        ),
        (
            {"comment": "https://youtu.be/dQw4w9WgXcQ https://youtu.be/bMt47exzvyg"},
            None,
        ),
        (
            {
                "description": "https://youtu.be/dQw4w9WgXcQ https://youtu.be/bMt47exzvyg"
            },
            None,
        ),
        ({"comment": "overture:youtube_id=dQw4w9WgXcQlong"}, None),
        ({"purl": "https://youtu.be/dQw4w9WgXcQlong"}, None),
        ({"purl": "https://evil.youtube.com/watch?v=dQw4w9WgXcQ"}, None),
        ({"purl": "https://example.org/youtube.com/watch?v=dQw4w9WgXcQ"}, None),
    ],
)
def test_extract_youtube_source_from_tags(
    tags: dict[str, str],
    expected: tuple[str, str] | None,
) -> None:
    assert audio.extract_youtube_source_from_tags(tags) == expected
    assert (
        audio.extract_youtube_source_from_tags(dict(reversed(list(tags.items()))))
        == expected
    )


async def test_ffprobe_theme_metadata_parses_duration_and_tags(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    payload = {
        "format": {
            "duration": "45.5",
            "tags": {
                "title": "Breaking Bad Theme",
                "comment": "overture:youtube_id=bMt47exzvyg",
            },
        }
    }
    _answer(monkeypatch, 0, json.dumps(payload).encode())

    metadata = await audio.ffprobe_theme_metadata(tmp_path / "theme.mp3")
    assert metadata is not None
    assert metadata.duration == pytest.approx(45.5)
    assert metadata.youtube_id == "bMt47exzvyg"
    assert metadata.youtube_id_source == "embedded_id"
    assert metadata.title == "Breaking Bad Theme"


async def test_downloaded_audio_yields_a_temporary_file(
    tmp_path: Path,
) -> None:
    async with (
        _serving(b"audio") as client,
        audio.downloaded_audio(
            client, "https://example.test/a.mp3", {}, config_dir=tmp_path
        ) as path,
    ):
        assert await asyncio.to_thread(path.read_bytes) == b"audio"
    assert not path.exists()


@pytest.mark.parametrize(
    ("returncode", "stdout", "expected"),
    [
        (0, b"SHA256=abc123\n", "abc123"),
        (1, b"", None),
        (0, b"MD5=abc123\n", None),
    ],
)
async def test_audio_hash_reads_ffmpeg_packet_hash(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    returncode: int,
    stdout: bytes,
    expected: str | None,
) -> None:
    calls = _answer(monkeypatch, returncode, stdout)

    assert await audio.audio_hash(tmp_path / "theme.mp3") == expected
    assert calls[0][calls[0].index("-c") + 1] == "copy"
    assert calls[0][calls[0].index("-map") + 1] == "0:a"


async def test_audio_over_the_size_limit_is_refused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(audio, "MAX_REMOTE_AUDIO_BYTES", 4)

    async with _serving(b"audio") as client:
        with pytest.raises(UpstreamError, match="exceeds 50 MiB"):
            async with audio.downloaded_audio(
                client, "https://example.test/a.mp3", {}, config_dir=tmp_path
            ):
                pass
    assert await asyncio.to_thread(lambda: list(tmp_path.rglob("*.mp3"))) == []
