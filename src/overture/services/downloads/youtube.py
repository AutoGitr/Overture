"""YouTubeResolver - download and transcode YouTube audio to MP3."""

lazy import asyncio
lazy import importlib.util
lazy import json
lazy import logging
lazy import math
lazy import re
lazy import shutil
lazy import sys
lazy from collections.abc import AsyncGenerator, Awaitable, Callable, Sequence
lazy from contextlib import asynccontextmanager
lazy from pathlib import Path

lazy from pydantic import BaseModel, ValidationError

lazy from overture.db.ledger import ContentFacts
lazy from overture.schemas.themes import ThemeSearchResult
lazy from overture.services.storage.content import Content
lazy from overture.utils.audio import (
    MAX_REMOTE_AUDIO_BYTES,
    audio_hash,
    ffprobe_duration,
)
lazy from overture.utils.errors import UnavailableError, UpstreamError
lazy from overture.utils.hashing import compute_bytes_hash
lazy from overture.utils.process import ProcessResult, run_process
lazy from overture.utils.progress import ProgressCallback, ProgressUpdate, StepProgress
lazy from overture.utils.rate_limit import RateLimitPause
lazy from overture.utils.temporary import operation_directory
lazy from overture.utils.threads import owned_thread

logger = logging.getLogger(__name__)

# Maximum wall-clock time allowed for each subprocess stage
_SEARCH_TIMEOUT = 30  # seconds - just a JSON metadata fetch
_DOWNLOAD_TIMEOUT = 300  # seconds - audio download
_TRANSCODE_TIMEOUT = 120  # seconds - ffmpeg transcode

#: YouTube rate-limits this address as a whole, whichever host a request uses.
_YOUTUBE = "youtube"

#: Lowercase yt-dlp output that means YouTube is rate-limiting this address.
_RATE_LIMIT_MARKERS = (
    "http error 429",
    "too many requests",
    "this content isn't available, try again later",
    "this content is not available, try again later",
)

#: Longest yt-dlp error line kept in a failure message.
_MAX_ERROR_DETAIL = 1000

#: LAME VBR quality themes are encoded at: V2, LAME's recommended transparent
#: setting. The YouTube source is already lossy, so a higher one only adds bytes.
_MP3_VBR_QUALITY = "2"

#: EBU R128 targets a theme is levelled to when loudness normalisation is on:
#: integrated loudness (LUFS), true peak (dBTP) and loudness range (LU).
_LOUDNORM_TARGET = "I=-16:TP=-1.5:LRA=11"

#: Sample rate a levelled theme is written at. loudnorm works at 192 kHz and
#: would output that rate; YouTube's Opus audio is 48 kHz.
_LEVELLED_SAMPLE_RATE = "48000"

#: The JSON block loudnorm prints after measuring.
_LOUDNORM_JSON_RE = re.compile(r'\{[^{}]*"input_i"[^{}]*\}')

#: Marks yt-dlp's progress lines, so they stand out from its other output.
_PROGRESS_PREFIX = "[progress]"

#: Marks the line yt-dlp describes the video with before it downloads it.
_VIDEO_PREFIX = "[video]"

#: The copy of the configured cookies one yt-dlp run reads, in its working folder.
_COOKIES_COPY = "cookies.txt"

_YTDLP_COMMAND = (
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
)

#: Programs theme downloads run, each with the flag that prints its version.
THEME_TOOLS = frozendict(
    {"deno": "--version", "ffmpeg": "-version", "ffprobe": "-version"}
)
#: Python packages theme downloads import or run.
THEME_PACKAGES = ("yt_dlp", "yt_dlp_ejs")


def theme_runtime_available() -> bool:
    """Return whether every local theme-download dependency is available."""
    return all(shutil.which(tool) for tool in THEME_TOOLS) and all(
        importlib.util.find_spec(package) for package in THEME_PACKAGES
    )


def _is_rate_limited(result: ProcessResult) -> bool:
    """Return whether a failed yt-dlp run was refused by YouTube's rate limit."""
    output = result.error_tail.lower()
    return any(marker in output for marker in _RATE_LIMIT_MARKERS)


def _failure_detail(result: ProcessResult) -> str:
    """Return the last ``ERROR:`` line, else the last line, of a failed run."""
    lines = [line.strip() for line in result.error_tail.splitlines() if line.strip()]
    errors = [line for line in lines if line.startswith("ERROR:")]
    explained = errors or lines
    detail = (
        explained[-1][:_MAX_ERROR_DETAIL]
        if explained
        else f"yt-dlp exited with status {result.returncode}"
    )
    if _is_rate_limited(result):
        return f"YouTube is rate limiting requests. {detail}"
    return detail


class _Video(BaseModel):
    """What yt-dlp says about a video, leaving out what it does not know."""

    id: str | None = None
    title: str | None = None
    channel: str | None = None
    uploader: str | None = None
    #: In seconds.
    duration: float | None = None


#: The extension of a theme, which is transcoded to MP3.
THEME_EXTENSION = ".mp3"


def _video_url(video_id: str) -> str:
    return f"https://www.youtube.com/watch?v={video_id}"


def _parse_search_output(stdout: bytes) -> list[ThemeSearchResult]:
    """Parse yt-dlp's JSON line for each video, naming a video once."""
    videos: dict[str, _Video] = {}
    try:
        for line in stdout.splitlines():
            video = _Video.model_validate_json(line)
            if video.id:
                videos.setdefault(video.id, video)
    except ValidationError as exc:
        raise UpstreamError("YouTube search gave an unreadable answer") from exc
    return [
        ThemeSearchResult(
            id=video_id,
            title=video.title or "",
            channel=video.channel or video.uploader,
            duration=round(video.duration) if video.duration else None,
        )
        for video_id, video in videos.items()
    ]


class YouTubeResolver:
    """Downloads audio from YouTube and transcodes it to VBR MP3."""

    def __init__(
        self,
        config_dir: Path,
        *,
        download_workers: int = 1,
        cookies_file: Path | None = None,
    ) -> None:
        """Work in *config_dir*, signed in to YouTube with *cookies_file* if given."""
        self._config_dir = config_dir
        self._cookies_file = cookies_file
        self._pauses = RateLimitPause[str]()
        # One more than the workers that download, so a search never waits for a
        # download to end.
        self._runs = asyncio.Semaphore(download_workers + 1)

    def _note_result(self, result: ProcessResult) -> None:
        """Start or lengthen the pause on a rate limit; reset it on success."""
        if result.returncode == 0:
            self._pauses.succeeded(_YOUTUBE)
        elif _is_rate_limited(result):
            pause = self._pauses.limited(_YOUTUBE)
            logger.warning("YouTube rate limit; pausing requests for %ss", pause)

    @asynccontextmanager
    async def _signed_in(self) -> AsyncGenerator[list[str]]:
        """Yield the options that sign one yt-dlp run in to YouTube, if configured.

        yt-dlp writes the cookies it ends with back to the file it read, so
        each run reads its own copy: runs at once never write over each other,
        and the configured file stays as it was exported. Without a cookies
        file there is nothing to copy, and no folder is made.

        Raises:
            UpstreamError: When the configured cookies file cannot be read.
        """
        if self._cookies_file is None:
            yield []
            return
        with operation_directory(self._config_dir) as folder:
            copy = Path(folder) / _COOKIES_COPY
            try:
                await owned_thread(shutil.copyfile, self._cookies_file, copy)
            except OSError as exc:
                raise UpstreamError(
                    f"Could not read YOUTUBE_COOKIES_FILE: {exc.strerror}"
                ) from exc
            yield ["--cookies", str(copy)]

    async def _yt_dlp(
        self,
        task: str,
        options: Sequence[str],
        *,
        deadline: float,
        on_line: Callable[[str], Awaitable[None]] | None = None,
    ) -> bytes:
        """Run yt-dlp once YouTube takes requests, and return what it printed.

        *task* names the run in an error.

        Raises:
            UpstreamError: When yt-dlp fails or takes longer than *deadline*.
        """
        await self._pauses.wait(_YOUTUBE)
        async with self._runs, self._signed_in() as signed_in:
            result = await _run(
                task,
                [*_YTDLP_COMMAND, *signed_in, *options],
                deadline=deadline,
                on_line=on_line,
            )
        self._note_result(result)
        if result.returncode != 0:
            raise UpstreamError(f"{task} failed: {_failure_detail(result)}")
        return result.stdout

    async def search(
        self,
        query: str = "",
        limit: int = 10,
        video_ids: Sequence[str] = (),
        *,
        wait: bool = True,
    ) -> list[ThemeSearchResult]:
        """Search YouTube for videos matching query or explicit video IDs.

        Without *wait*, a rate-limit pause fails the search instead of
        holding it, so someone waiting on the answer is told at once.

        Raises:
            UpstreamError: When the search fails or is paused without *wait*.
        """
        targets = [f"ytsearch{limit}:{query.strip()}"] if query.strip() else []
        targets += [_video_url(video_id) for video_id in video_ids]
        if not targets:
            return []
        if not wait and (delay := self._pauses.remaining(_YOUTUBE)) > 0:
            raise UnavailableError(
                f"YouTube is rate limiting requests; try again in {math.ceil(delay)}s"
            )
        return _parse_search_output(
            await self._yt_dlp(
                "YouTube search",
                [
                    *targets,
                    "--dump-json",
                    "--flat-playlist",
                    "--no-download",
                    "--ignore-errors",
                ],
                deadline=_SEARCH_TIMEOUT,
            )
        )

    async def download_audio(
        self,
        youtube_id: str,
        min_duration: int,
        max_duration: int,
        progress_callback: ProgressCallback | None = None,
        *,
        normalize_loudness: bool,
    ) -> tuple[Content, str | None]:
        """Download audio from YouTube, validate duration, transcode to MP3.

        With *normalize_loudness*, the theme is levelled to
        :data:`_LOUDNORM_TARGET` on the way.

        Raises:
            UpstreamError: When the audio cannot be fetched or transcoded, or
                is outside the allowed range.
        """
        progress = StepProgress(
            progress_callback or _discard_progress,
            (
                "downloading",
                *(("measuring",) if normalize_loudness else ()),
                "transcoding",
                "finalizing",
            ),
        )
        with operation_directory(self._config_dir) as folder:
            tmp_dir = Path(folder)
            source, video = await self._download_source(
                youtube_id, tmp_dir, progress, min_duration, max_duration
            )
            mp3_path = await self._transcode(
                source,
                tmp_dir,
                video,
                progress,
                youtube_id=youtube_id,
                normalize_loudness=normalize_loudness,
            )
            if (await owned_thread(mp3_path.stat)).st_size > MAX_REMOTE_AUDIO_BYTES:
                raise UpstreamError("Theme output exceeds 50 MiB limit")
            duration = await ffprobe_duration(mp3_path)
            if duration is None or not min_duration <= duration <= max_duration:
                raise UpstreamError("Downloaded audio has invalid duration")
            await progress.enter("finalizing")
            data = await owned_thread(mp3_path.read_bytes)
            facts = ContentFacts(
                compute_bytes_hash(data),
                # The audio without its tags, which a server keeping its own
                # copy is compared by.
                await audio_hash(mp3_path),
                duration=round(duration),
            )
            return Content(data, facts, THEME_EXTENSION), video.title or None

    async def _download_source(
        self,
        youtube_id: str,
        tmp_dir: Path,
        progress: StepProgress,
        min_duration: int,
        max_duration: int,
    ) -> tuple[Path, _Video]:
        """Download a video's audio stream, unless the video is too short or long.

        One run asks YouTube once: yt-dlp describes the video, and goes on only
        when its duration is within the limits.

        Raises:
            UpstreamError: When the video is outside the limits, or the download
                fails or writes no file.
        """
        await progress.enter("downloading")
        video = _Video()

        async def on_line(line: str) -> None:
            nonlocal video
            if line.startswith(_VIDEO_PREFIX):
                video = _Video.model_validate_json(line.removeprefix(_VIDEO_PREFIX))
            elif (fraction := _ytdlp_fraction(line)) is not None:
                await progress.report(fraction)

        await self._yt_dlp(
            "Download",
            [
                "--print",
                f"pre_process:{_VIDEO_PREFIX}%(.{{title,duration}})j",
                # Printing alone would neither download nor report progress.
                "--no-simulate",
                "--progress",
                "--match-filters",
                f"duration >= {min_duration} & duration <= {max_duration}",
                "--max-filesize",
                str(MAX_REMOTE_AUDIO_BYTES),
                "-x",  # extract audio
                "--audio-format",
                "best",
                "--newline",  # one progress line per update
                "--progress-template",
                f"download:{_PROGRESS_PREFIX} %(progress._percent_str)s",
                # A folder given as a path is not read as an output template.
                "-P",
                str(tmp_dir),
                "-o",
                "audio.%(ext)s",
                _video_url(youtube_id),
            ],
            deadline=_DOWNLOAD_TIMEOUT,
            on_line=on_line,
        )
        duration = int(video.duration or 0)
        if duration < min_duration:
            raise UpstreamError(
                f"Duration {duration}s is below minimum {min_duration}s"
            )
        if duration > max_duration:
            raise UpstreamError(f"Duration {duration}s exceeds maximum {max_duration}s")

        def find_audio() -> Path | None:
            return next(
                (path for path in tmp_dir.iterdir() if path.stem == "audio"), None
            )

        source = await owned_thread(find_audio)
        if source is None:
            raise UpstreamError("Downloaded file not found")
        if (await owned_thread(source.stat)).st_size > MAX_REMOTE_AUDIO_BYTES:
            raise UpstreamError("Theme source exceeds 50 MiB limit")
        return source, video

    @staticmethod
    async def _transcode(
        source: Path,
        tmp_dir: Path,
        video: _Video,
        progress: StepProgress,
        *,
        youtube_id: str,
        normalize_loudness: bool,
    ) -> Path:
        """Transcode to VBR MP3, reporting the progress ffmpeg prints.

        Only the first audio stream is kept, and only Overture's own tags are
        written, so the file does not depend on what the source carried.

        Raises:
            UpstreamError: When the transcode fails or times out.
        """
        levelling: list[str] = []
        if normalize_loudness:
            await progress.enter("measuring")
            measured = await _measure_loudness(source)
            levelling = [
                "-af",
                f"loudnorm={_LOUDNORM_TARGET}:{measured}:linear=true",
                "-ar",
                _LEVELLED_SAMPLE_RATE,
            ]
        await progress.enter("transcoding")
        mp3_path = tmp_dir / "theme.mp3"

        async def on_line(line: str) -> None:
            if (fraction := _ffmpeg_fraction(line, video.duration or 0)) is not None:
                await progress.report(fraction)

        cmd = [
            "ffmpeg",
            "-y",
            "-nostats",
            "-progress",
            "pipe:1",  # machine-readable progress, one key per line
            "-i",
            str(source),
            "-map",
            "0:a:0",
            "-map_metadata",
            "-1",
            *levelling,
            "-c:a",
            "libmp3lame",
            "-q:a",
            _MP3_VBR_QUALITY,
            "-id3v2_version",
            "3",
        ]
        if video.title:
            cmd.extend(["-metadata", f"title={video.title}"])
        cmd.extend(["-metadata", f"comment=overture:youtube_id={youtube_id}"])
        cmd.append(str(mp3_path))

        await _ffmpeg("Transcode", cmd, on_line=on_line)
        return mp3_path


async def _run(
    task: str,
    command: Sequence[str],
    *,
    deadline: float,
    on_line: Callable[[str], Awaitable[None]] | None = None,
) -> ProcessResult:
    """Run *command*, which an error names as *task*.

    Raises:
        UpstreamError: When it cannot start, or is not done within *deadline*
            seconds.
    """
    try:
        return await run_process(command, deadline=deadline, on_line=on_line)
    except TimeoutError as exc:
        raise UpstreamError(f"{task} timed out") from exc
    except OSError as exc:
        raise UpstreamError(f"{task} could not start: {exc.strerror}") from exc


async def _ffmpeg(
    task: str,
    command: Sequence[str],
    *,
    on_line: Callable[[str], Awaitable[None]] | None = None,
) -> str:
    """Run ffmpeg, and return the end of what it wrote to standard error.

    Raises:
        UpstreamError: When ffmpeg fails or times out.
    """
    result = await _run(task, command, deadline=_TRANSCODE_TIMEOUT, on_line=on_line)
    if result.returncode != 0:
        raise UpstreamError(f"{task} failed: {result.error_tail[:200]}")
    return result.error_tail


async def _measure_loudness(source: Path) -> str:
    """Measure *source* against the loudnorm target; return the second pass's options.

    Raises:
        UpstreamError: When ffmpeg fails, times out, or measures no loudness.
    """
    output = await _ffmpeg(
        "Loudness measurement",
        [
            "ffmpeg",
            "-hide_banner",
            "-nostdin",
            "-nostats",
            "-i",
            str(source),
            "-map",
            "0:a:0",
            "-af",
            f"loudnorm={_LOUDNORM_TARGET}:print_format=json",
            "-f",
            "null",
            "-",
        ],
    )
    return _loudnorm_measurement(output)


def _loudnorm_measurement(output: str) -> str:
    """Return the measured-value options from loudnorm's printed JSON.

    Raises:
        UpstreamError: When the output holds no finite measurement, as for
            silent audio.
    """
    blocks = _LOUDNORM_JSON_RE.findall(output)
    if not blocks:
        raise UpstreamError("Loudness measurement printed no result")
    measured: dict[str, str] = json.loads(blocks[-1])
    options = {
        "measured_I": measured.get("input_i"),
        "measured_TP": measured.get("input_tp"),
        "measured_LRA": measured.get("input_lra"),
        "measured_thresh": measured.get("input_thresh"),
        "offset": measured.get("target_offset"),
    }
    try:
        values = {name: float(value or "nan") for name, value in options.items()}
    except ValueError as exc:
        raise UpstreamError("Loudness measurement is not a number") from exc
    if not all(math.isfinite(value) for value in values.values()):
        raise UpstreamError("Audio is too quiet to measure its loudness")
    return ":".join(f"{name}={value}" for name, value in values.items())


async def _discard_progress(update: ProgressUpdate) -> None:
    """Ignore progress, for a caller that asked for none."""


def _ytdlp_fraction(line: str) -> float | None:
    """Return how far along one yt-dlp progress line is, if it is one."""
    if not line.startswith(_PROGRESS_PREFIX):
        return None
    try:
        return float(line.removeprefix(_PROGRESS_PREFIX).strip().rstrip("%")) / 100
    except ValueError:
        return None


def _ffmpeg_fraction(line: str, duration: float) -> float | None:
    """Return how far along one ffmpeg progress line is, if it is one."""
    key, _, value = line.partition("=")
    if key != "out_time_us" or not duration:
        return None
    try:
        return int(value) / (duration * 1_000_000)
    except ValueError:
        return None
