"""YouTube resolver subprocess parsing tests using fakes."""

lazy import asyncio
lazy import contextlib
lazy import json
lazy import sys
lazy from importlib.machinery import ModuleSpec
lazy from pathlib import Path
lazy from typing import Any, cast

lazy import pytest
lazy import yt_dlp

lazy from overture.schemas.themes import ThemeSearchResult
lazy from overture.services.downloads import youtube as module
lazy from overture.services.downloads.youtube import (
    YouTubeResolver,
)
lazy from overture.services.storage.content import Content
lazy from overture.utils import progress as progress_module
lazy from overture.utils import rate_limit
lazy from overture.utils.errors import UnavailableError, UpstreamError
lazy from overture.utils.process import ProcessResult
lazy from overture.utils.progress import ProgressUpdate
lazy from tests.helpers.factories import theme_audio
lazy from tests.helpers.pause_clock import PauseClock
lazy from tests.helpers.scenarios import left_in
lazy from tests.helpers.waits import HANG_GUARD


@pytest.fixture(autouse=True)
def _pauses_on_a_fake_clock(pause_clock: PauseClock) -> None:
    """Keep rate-limit pauses from delaying resolver tests."""


async def test_search_parses_json_lines(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    payload = "\n".join(
        [
            json.dumps(
                {
                    "id": "abcDEF123_4",
                    "title": "Theme",
                    "channel": "Channel",
                    "duration": 120,
                }
            ),
            "",
        ]
    ).encode()

    async def fake_exec(_args: object, **_kwargs: object) -> ProcessResult:
        return ProcessResult(0, payload, "")

    monkeypatch.setattr(module, "run_process", fake_exec)

    assert await YouTubeResolver(tmp_path).search("theme", limit=1) == [
        ThemeSearchResult(
            id="abcDEF123_4",
            title="Theme",
            channel="Channel",
            duration=120,
        )
    ]


async def test_search_with_video_ids_and_deduplication(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    commands: list[tuple[object, ...]] = []
    payload = "\n".join(
        [
            json.dumps(
                {
                    "id": "vid_first_1",
                    "title": "Theme 1",
                    "channel": "Channel 1",
                    "duration": 120,
                }
            ),
            json.dumps(
                {
                    "id": "vid_second2",
                    "title": "Theme 2",
                    "channel": "Channel 2",
                    "duration": 180,
                }
            ),
            # Duplicate returned by yt-dlp
            json.dumps(
                {
                    "id": "vid_first_1",
                    "title": "Theme 1 duplicate",
                    "channel": "Channel 1",
                    "duration": 120,
                }
            ),
        ]
    ).encode()

    async def fake_exec(args: list[str], **_kwargs: object) -> ProcessResult:
        commands.append(tuple(args))
        return ProcessResult(0, payload, "")

    monkeypatch.setattr(module, "run_process", fake_exec)

    results = await YouTubeResolver(tmp_path).search(
        "query string", limit=5, video_ids=["vid_second2"]
    )
    assert len(results) == 2
    assert [r.id for r in results] == ["vid_first_1", "vid_second2"]
    assert commands == [
        (
            sys.executable,
            "-m",
            "yt_dlp",
            "--ignore-config",
            "--js-runtimes",
            "deno",
            "--sleep-requests",
            "1",
            "--color",
            "never",
            "ytsearch5:query string",
            "https://www.youtube.com/watch?v=vid_second2",
            "--dump-json",
            "--flat-playlist",
            "--no-download",
            "--ignore-errors",
        )
    ]


async def test_search_empty_when_no_query_and_no_video_ids(tmp_path: Path) -> None:
    assert await YouTubeResolver(tmp_path).search("", limit=10, video_ids=[]) == []


def test_theme_runtime_requires_all_binaries_and_ejs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def available_binary(_binary: str) -> str:
        return "/bin/tool"

    def available_module(_name: str, _package: str | None = None) -> ModuleSpec:
        return ModuleSpec("yt_dlp_ejs", loader=None)

    monkeypatch.setattr(module.shutil, "which", available_binary)
    monkeypatch.setattr(module.importlib.util, "find_spec", available_module)
    assert module.theme_runtime_available() is True

    def missing_deno(binary: str) -> str | None:
        return None if binary == "deno" else "/bin/tool"

    monkeypatch.setattr(module.shutil, "which", missing_deno)
    assert module.theme_runtime_available() is False


@pytest.mark.parametrize("stage", ["search", "download"])
@pytest.mark.parametrize(
    ("output", "detail"),
    [
        (
            "[youtube] Downloading webpage\n" * 30
            + "ERROR: HTTP Error 429: Too Many Requests token=secret\n"
            + "WARNING: request failed\n",
            "ERROR: HTTP Error 429: Too Many Requests token=secret",
        ),
        ("ERROR: Video unavailable. This video is private", "This video is private"),
        ("HTTP Error 403 token=secret", "HTTP Error 403 token=secret"),
        ("", "yt-dlp exited with status 1"),
    ],
)
async def test_youtube_failures_preserve_the_reason(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    stage: str,
    output: str,
    detail: str,
) -> None:
    async def run(_args: object, **_kwargs: object) -> ProcessResult:
        return ProcessResult(1, b"", output)

    monkeypatch.setattr(module, "run_process", run)
    resolver = YouTubeResolver(tmp_path)
    operation = (
        resolver.search("theme")
        if stage == "search"
        else resolver.download_audio("abcDEF123_4", 30, 300, normalize_loudness=False)
    )
    with pytest.raises(UpstreamError, match="failed") as exc:
        await operation
    message = str(exc.value)
    assert detail in message
    assert "\n" not in message
    assert "Downloading webpage" not in message
    assert not left_in(tmp_path)


async def test_youtube_errors_are_bounded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def run(_args: object, **_kwargs: object) -> ProcessResult:
        return ProcessResult(
            1, b"", "ERROR: token=" + "secret" * 1000 + " " + "x" * 2000
        )

    monkeypatch.setattr(module, "run_process", run)
    with pytest.raises(UpstreamError, match="YouTube search failed") as exc:
        await YouTubeResolver(tmp_path).search("theme")
    message = str(exc.value)
    assert message.startswith("YouTube search failed: ERROR: token=secret")
    assert len(message) == len("YouTube search failed: ") + 1000


_RATE_LIMITED = ProcessResult(1, b"", "ERROR: HTTP Error 429: Too Many Requests")
_SUCCEEDED = ProcessResult(0, b"", "")


@pytest.mark.parametrize(
    ("reason", "waits"),
    [
        ("HTTP Error 429: Too Many Requests", [60]),
        ("This content isn't available, try again later", [60]),
        ("HTTP Error 403: Forbidden", []),
        ("Video unavailable", []),
        ("Sign in to confirm you're not a bot", []),
    ],
)
async def test_only_explicit_rate_limits_pause_later_requests(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    pause_clock: PauseClock,
    reason: str,
    waits: list[int],
) -> None:
    calls = 0

    async def run(_args: object, **_kwargs: object) -> ProcessResult:
        nonlocal calls
        calls += 1
        return ProcessResult(1, b"", f"ERROR: {reason}")

    monkeypatch.setattr(module, "run_process", run)
    resolver = YouTubeResolver(tmp_path)
    with pytest.raises(UpstreamError) as exc:
        await resolver.download_audio("abcDEF123_4", 30, 300, normalize_loudness=False)
    assert ("YouTube is rate limiting requests" in str(exc.value)) == bool(waits)
    with pytest.raises(UpstreamError, match="YouTube search failed"):
        await resolver.search("theme")
    assert pause_clock.waits == waits
    assert calls == 2


async def test_repeated_rate_limits_back_off_until_a_request_succeeds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pause_clock: PauseClock
) -> None:
    outcomes = iter([*[_RATE_LIMITED] * 6, _SUCCEEDED, _RATE_LIMITED, _SUCCEEDED])

    async def run(_args: object, **_kwargs: object) -> ProcessResult:
        return next(outcomes)

    monkeypatch.setattr(module, "run_process", run)
    resolver = YouTubeResolver(tmp_path)
    for _ in range(9):
        with contextlib.suppress(UpstreamError):
            await resolver.search("theme")
    assert pause_clock.waits == [60, 120, 240, 480, 900, 900, 60]


async def test_a_paused_search_without_wait_fails_at_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pause_clock: PauseClock
) -> None:
    outcomes = iter([_RATE_LIMITED, _SUCCEEDED])
    calls = 0

    async def run(_args: object, **_kwargs: object) -> ProcessResult:
        nonlocal calls
        calls += 1
        return next(outcomes)

    monkeypatch.setattr(module, "run_process", run)
    resolver = YouTubeResolver(tmp_path)
    with pytest.raises(UpstreamError, match="YouTube is rate limiting requests"):
        await resolver.search("theme")
    pause_clock.now += 30.5
    with pytest.raises(
        UnavailableError, match=r"rate limiting requests; try again in 30s"
    ):
        await resolver.search("theme", wait=False)
    assert calls == 1
    pause_clock.now += 30
    assert await resolver.search("theme", wait=False) == []
    assert pause_clock.waits == []


async def test_an_in_flight_rate_limit_extends_a_waiting_requests_pause(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pause_clock: PauseClock
) -> None:
    in_flight = asyncio.Event()
    release = asyncio.Event()
    calls: list[float] = []

    async def run(_args: object, **_kwargs: object) -> ProcessResult:
        calls.append(pause_clock.now)
        if len(calls) == 1:
            in_flight.set()
            await release.wait()
            return _RATE_LIMITED
        return _RATE_LIMITED if len(calls) == 2 else _SUCCEEDED

    async def limited_search() -> None:
        with pytest.raises(UpstreamError, match="YouTube is rate limiting requests"):
            await resolver.search("theme")

    async def sleep(delay: float) -> None:
        # The search started before the pause is refused while this one sleeps.
        release.set()
        await slow
        await pause_clock.sleep(delay)

    monkeypatch.setattr(module, "run_process", run)
    monkeypatch.setattr(rate_limit, "sleep", sleep)
    resolver = YouTubeResolver(tmp_path)
    slow = asyncio.create_task(limited_search())
    await in_flight.wait()
    await limited_search()
    assert await resolver.search("theme") == []
    # 60s for the first rate limit, then the in-flight one doubles it to 120s.
    assert calls == [100, 100, 220]
    assert pause_clock.waits == [60, 60]


LOUDNORM_OUTPUT = """[Parsed_loudnorm_0 @ 0x1]
{
	"input_i" : "-9.15",
	"input_tp" : "0.42",
	"input_lra" : "6.30",
	"input_thresh" : "-19.40",
	"output_i" : "-16.02",
	"output_tp" : "-1.50",
	"output_lra" : "5.10",
	"output_thresh" : "-26.20",
	"normalization_type" : "linear",
	"target_offset" : "0.02"
}
"""


#: What yt-dlp says about the video the fake downloads.
VIDEO = '{"title": "Theme", "duration": 120}'


async def _yt_dlp(args: list[str], video: str, *printed: str, **run: Any) -> None:
    """Do what yt-dlp does with *args*: describe *video*, then download it if wanted."""
    options: dict[str, Any] = {**yt_dlp.parse_options(args[3:]).ydl_opts}
    on_line = run["on_line"]
    await on_line(f"[video]{video}")
    if options["match_filter"](json.loads(video)) is not None:
        return
    for line in printed:
        await on_line(line)
    with yt_dlp.YoutubeDL(cast("Any", {**options, "quiet": True})) as ydl:
        path = ydl.prepare_filename({"id": "abcDEF123_4", "ext": "webm"})
    await asyncio.to_thread(Path(path).write_bytes, b"source audio")


def _fake_tools(
    monkeypatch: pytest.MonkeyPatch,
    *,
    video: str = VIDEO,
    measured: str = LOUDNORM_OUTPUT,
    theme: bytes = b"mp3 audio",
    lasts: float | None = 120,
    printed: dict[str, list[str]] | None = None,
    outcomes: dict[str, ProcessResult | OSError] | None = None,
) -> list[list[str]]:
    """Fake yt-dlp, ffmpeg and ffprobe; return the commands run.

    *printed* are the lines "yt-dlp" and "ffmpeg" print, and *outcomes* how
    they, or "measure", end without having done anything.
    """
    commands: list[list[str]] = []

    async def run(args: list[str], **options: Any) -> ProcessResult:
        commands.append(args)
        tool = "measure" if "null" in args else args[0]
        if args[:3] == [sys.executable, "-m", "yt_dlp"]:
            tool = "yt-dlp"
        outcome = (outcomes or {}).get(tool)
        if isinstance(outcome, OSError):
            raise outcome
        if outcome is not None:
            return outcome
        lines = (printed or {}).get(tool, [])
        if tool == "yt-dlp":
            await _yt_dlp(args, video, *lines, **options)
        elif tool == "ffmpeg":
            for line in lines:
                await options["on_line"](line)
            await asyncio.to_thread(Path(args[-1]).write_bytes, theme)
        return ProcessResult(0, b"", measured)

    async def duration(_path: Path) -> float | None:
        return lasts

    monkeypatch.setattr(module, "run_process", run)
    monkeypatch.setattr(module, "ffprobe_duration", duration)
    return commands


async def _download(
    config_dir: Path, *, normalize_loudness: bool = False, **options: Any
) -> tuple[Content, str | None]:
    return await YouTubeResolver(config_dir, **options).download_audio(
        "abcDEF123_4", 30, 300, normalize_loudness=normalize_loudness
    )


async def test_download_audio_validates_output_and_preserves_metadata(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    commands = _fake_tools(monkeypatch)

    assert await _download(tmp_path) == (
        theme_audio(b"mp3 audio", duration=120),
        "Theme",
    )
    assert not left_in(tmp_path)
    [_, transcode] = commands
    options = transcode[transcode.index("-i") + 2 : -1]
    assert options == [
        "-map",
        "0:a:0",
        "-map_metadata",
        "-1",
        "-c:a",
        "libmp3lame",
        "-q:a",
        "2",
        "-id3v2_version",
        "3",
        "-metadata",
        "title=Theme",
        "-metadata",
        "comment=overture:youtube_id=abcDEF123_4",
    ]


async def test_download_audio_works_in_a_folder_named_like_a_template(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _fake_tools(monkeypatch)
    config_dir = tmp_path / "themes %(id)s 100%%"

    theme, _ = await _download(config_dir)

    assert theme.data == b"mp3 audio"


async def test_download_audio_levels_loudness_in_two_passes(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    commands = _fake_tools(monkeypatch)

    await _download(tmp_path, normalize_loudness=True)

    [_, measure, transcode] = commands
    assert measure[measure.index("-af") + 1] == (
        "loudnorm=I=-16:TP=-1.5:LRA=11:print_format=json"
    )
    assert transcode[transcode.index("-af") + 1] == (
        "loudnorm=I=-16:TP=-1.5:LRA=11:measured_I=-9.15:measured_TP=0.42"
        ":measured_LRA=6.3:measured_thresh=-19.4:offset=0.02:linear=true"
    )
    assert transcode[transcode.index("-ar") + 1] == "48000"


async def test_download_audio_reports_the_progress_its_tools_print(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _fake_tools(
        monkeypatch,
        printed={
            "yt-dlp": [
                "[download] Destination: audio.webm",
                "[progress]  50.0%",
                "[progress] N/A",
            ],
            "ffmpeg": ["out_time_us=60000000", "out_time_us=N/A", "progress=end"],
        },
    )
    monkeypatch.setattr(progress_module, "_MIN_INTERVAL", 0)
    reported: list[ProgressUpdate] = []

    async def record(update: ProgressUpdate) -> None:
        reported.append(update)

    await YouTubeResolver(tmp_path).download_audio(
        "abcDEF123_4",
        min_duration=30,
        max_duration=300,
        progress_callback=record,
        normalize_loudness=False,
    )

    assert reported == [
        ProgressUpdate(0, "downloading", 1, 3),
        ProgressUpdate(17, "downloading", 1, 3),
        ProgressUpdate(33, "transcoding", 2, 3),
        ProgressUpdate(50, "transcoding", 2, 3),
        ProgressUpdate(67, "finalizing", 3, 3),
    ]


@pytest.mark.parametrize(
    ("goes_wrong", "message"),
    [
        ({"video": '{"duration": 5}'}, "Duration 5s is below minimum 30s"),
        ({"video": '{"duration": 900}'}, "Duration 900s exceeds maximum 300s"),
        ({"video": '{"duration": null}'}, "Duration 0s is below minimum 30s"),
        ({"lasts": None}, "Downloaded audio has invalid duration"),
        ({"lasts": 20}, "Downloaded audio has invalid duration"),
        ({"theme": b"x" * 21}, "Theme output exceeds 50 MiB"),
        ({"outcomes": {"yt-dlp": TimeoutError()}}, "Download timed out"),
        (
            {"outcomes": {"yt-dlp": OSError(12, "Cannot allocate memory")}},
            "Download could not start: Cannot allocate memory",
        ),
        ({"outcomes": {"ffmpeg": TimeoutError()}}, "Transcode timed out"),
        (
            {"outcomes": {"ffmpeg": ProcessResult(1, b"", "Invalid data found")}},
            "Transcode failed: Invalid data found",
        ),
        ({"outcomes": {"measure": TimeoutError()}}, "Loudness measurement timed out"),
        (
            {"outcomes": {"measure": ProcessResult(1, b"", "no audio")}},
            "Loudness measurement failed: no audio",
        ),
        (
            {"measured": LOUDNORM_OUTPUT.replace("-9.15", "loud")},
            "Loudness measurement is not a number",
        ),
        (
            {"measured": LOUDNORM_OUTPUT.replace("-9.15", "-inf")},
            "Audio is too quiet to measure its loudness",
        ),
        ({"measured": "nothing"}, "Loudness measurement printed no result"),
    ],
)
async def test_a_download_that_goes_wrong_says_why(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    goes_wrong: dict[str, Any],
    message: str,
) -> None:
    monkeypatch.setattr(module, "MAX_REMOTE_AUDIO_BYTES", 20)
    _fake_tools(monkeypatch, **goes_wrong)

    with pytest.raises(UpstreamError, match=message):
        await _download(tmp_path, normalize_loudness=True)

    assert not left_in(tmp_path)


async def test_a_source_over_the_size_limit_or_missing_is_no_theme(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _fake_tools(monkeypatch)
    monkeypatch.setattr(module, "MAX_REMOTE_AUDIO_BYTES", 5)
    with pytest.raises(UpstreamError, match="Theme source exceeds 50 MiB"):
        await _download(tmp_path)

    async def left_a_part(args: list[str], **options: Any) -> ProcessResult:
        await options["on_line"](f"[video]{VIDEO}")
        folder = Path(args[args.index("-P") + 1])
        await asyncio.to_thread((folder / "audio.webm.part").write_bytes, b"part")
        return ProcessResult(0, b"", "")

    monkeypatch.setattr(module, "run_process", left_a_part)
    with pytest.raises(UpstreamError, match="Downloaded file not found"):
        await _download(tmp_path)


async def test_a_search_passes_over_what_is_no_video(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    outputs = iter([b'{"title": "No id"}\n{"id": "abcDEF123_4"}\n', b"not json"])

    async def run(_args: object, **_kwargs: object) -> ProcessResult:
        return ProcessResult(0, next(outputs), "")

    monkeypatch.setattr(module, "run_process", run)
    resolver = YouTubeResolver(tmp_path)

    assert [found.id for found in await resolver.search("theme")] == ["abcDEF123_4"]
    with pytest.raises(UpstreamError, match="gave an unreadable answer"):
        await resolver.search("theme")


async def test_a_search_never_waits_for_a_download_to_end(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    downloading = asyncio.Semaphore(0)

    async def run(args: list[str], **_kwargs: object) -> ProcessResult:
        if "--dump-json" not in args:
            downloading.release()
            await asyncio.Event().wait()
        return ProcessResult(0, b"", "")

    monkeypatch.setattr(module, "run_process", run)
    resolver = YouTubeResolver(tmp_path, download_workers=2)
    downloads = [
        asyncio.create_task(
            resolver.download_audio("abcDEF123_4", 30, 300, normalize_loudness=False)
        )
        for _ in range(2)
    ]
    async with asyncio.timeout(HANG_GUARD):
        for _ in downloads:
            await downloading.acquire()
        assert await resolver.search("theme") == []

    for download in downloads:
        download.cancel()
    await asyncio.gather(*downloads, return_exceptions=True)


_COOKIES = (
    "# Netscape HTTP Cookie File\n"
    ".youtube.com\tTRUE\t/\tTRUE\t2147483647\tSID\texported\n"
)


def _cookies_file(tmp_path: Path) -> Path:
    path = tmp_path / "cookies.txt"
    path.write_text(_COOKIES)
    return path


async def test_search_signs_in_with_a_copy_of_the_cookies_file(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cookies = _cookies_file(tmp_path)
    config_dir = tmp_path / "config"
    read: list[str] = []

    async def fake_exec(args: list[str], **_kwargs: object) -> ProcessResult:
        copy = Path(args[args.index("--cookies") + 1])
        read.append(await asyncio.to_thread(copy.read_text))
        assert copy != cookies
        assert copy.is_relative_to(config_dir)
        # yt-dlp writes the cookies it ends with back to the file it read.
        await asyncio.to_thread(copy.write_text, "# rotated\n")
        return ProcessResult(0, b"", "")

    monkeypatch.setattr(module, "run_process", fake_exec)

    resolver = YouTubeResolver(config_dir, cookies_file=cookies)
    assert await resolver.search("theme") == []
    assert await resolver.search("theme") == []

    assert read == [_COOKIES, _COOKIES]
    assert cookies.read_text() == _COOKIES
    assert not left_in(config_dir)


async def test_search_without_cookies_makes_no_folder(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config_dir = tmp_path / "config"
    config_dir.mkdir()

    async def fake_exec(args: list[str], **_kwargs: object) -> ProcessResult:
        assert "--cookies" not in args
        assert list(config_dir.iterdir()) == []
        return ProcessResult(0, b"", "")

    monkeypatch.setattr(module, "run_process", fake_exec)

    assert await YouTubeResolver(config_dir).search("theme") == []


async def test_a_download_signs_in_and_keeps_the_cookies_file(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    cookies = _cookies_file(tmp_path)
    commands = _fake_tools(monkeypatch)

    theme, _ = await _download(tmp_path / "config", cookies_file=cookies)

    assert theme.data == b"mp3 audio"
    assert "--cookies" in commands[0]
    assert cookies.read_text() == _COOKIES


async def test_an_unreadable_cookies_file_fails_downloads_and_searches_naming_it(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _fake_tools(monkeypatch)
    resolver = YouTubeResolver(tmp_path, cookies_file=tmp_path / "gone.txt")

    with pytest.raises(UpstreamError, match="YOUTUBE_COOKIES_FILE"):
        await resolver.download_audio(
            "abcDEF123_4", min_duration=30, max_duration=300, normalize_loudness=False
        )
    with pytest.raises(UpstreamError, match="Could not read YOUTUBE_COOKIES_FILE"):
        await resolver.search("theme")


async def test_a_theme_without_a_title_is_tagged_with_its_video_alone(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    commands = _fake_tools(monkeypatch, video='{"title": null, "duration": 120}')

    _, title = await _download(tmp_path)

    assert title is None
    assert not any(argument.startswith("title=") for argument in commands[1])
