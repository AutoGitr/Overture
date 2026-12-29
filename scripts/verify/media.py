"""The generated media the disposable servers hold.

Every title is made up, so nothing depends on an outside service: Jellyfin and
Emby read each one's details from its NFO file, and Plex is told them.
"""

lazy import subprocess
lazy from collections.abc import Sequence
lazy from dataclasses import dataclass
lazy from itertools import count
lazy from pathlib import Path

lazy from overture.domain import MediaType

#: Where the containers see the media folder.
SERVER_MEDIA = "/media"
#: More than the 200 members Overture adds to a Jellyfin or Emby collection in
#: one request, so holding them all takes several.
MOVIES = 220
#: A second movie library, for collections that span libraries.
FILMS = 12
SHOWS = 8
SEASONS = 2
EPISODES = 2

GENRES = ("Action", "Comedy", "Drama", "Horror", "Romance")
RATINGS = ("G", "PG", "R")
TAGS = ("Seen", "Loaned")
FIRST_YEAR = 1980
YEARS = 40
#: TMDB numbers no real title has, which match a title across the servers.
FIRST_TMDB_ID = 900_000_000

_SUBTITLE = "1\n00:00:00,000 --> 00:00:01,000\nA line\n"


@dataclass(frozen=True, slots=True)
class Clip:
    """How one of the videos the titles share is encoded."""

    size: str
    video: str
    audio: str
    audio_languages: tuple[str, ...]
    subtitle_languages: tuple[str, ...] = ()

    def arguments(self, subtitle: Path) -> list[str]:
        """What FFmpeg is given to make the clip, before the file it writes."""
        inputs = [
            *("-f", "lavfi", "-i", f"testsrc=size={self.size}:rate=5:duration=2"),
            *("-f", "lavfi", "-i", "sine=duration=2"),
            *("-i", str(subtitle)),
        ]
        maps = ["-map", "0"]
        for index, language in enumerate(self.audio_languages):
            maps += ["-map", "1", f"-metadata:s:a:{index}", f"language={language}"]
        for index, language in enumerate(self.subtitle_languages):
            maps += ["-map", "2", f"-metadata:s:s:{index}", f"language={language}"]
        codecs = ["-c:v", self.video, "-pix_fmt", "yuv420p", "-c:a", self.audio]
        return [*inputs, *maps, *codecs]


#: Most titles play the first. Plex draws pictures from each video as it scans,
#: which takes it seconds for a large one.
CLIPS = (
    Clip("320x240", "mpeg4", "libmp3lame", ("fre",)),
    Clip("1920x1080", "libx264", "aac", ("eng",)),
    Clip("1280x720", "libx264", "ac3", ("eng", "ger"), ("eng",)),
    Clip("3840x2160", "libx265", "eac3", ("jpn",), ("eng", "swe")),
)


@dataclass(frozen=True, slots=True)
class Title:
    """One made-up movie or show, whose number decides everything about it."""

    media_type: MediaType
    name: str
    number: int

    @property
    def folder(self) -> str:
        """The name of its folder, and of a movie's file."""
        return f"{self.name} ({self.year})"

    @property
    def year(self) -> int:
        """The year it was released."""
        return FIRST_YEAR + self.number % YEARS

    @property
    def genre(self) -> str:
        """Its one genre."""
        return GENRES[self.number % len(GENRES)]

    @property
    def rating(self) -> str:
        """Its content rating."""
        return RATINGS[self.number % len(RATINGS)]

    @property
    def tag(self) -> str:
        """The label it has on each server."""
        return TAGS[self.number % len(TAGS)]

    @property
    def clip(self) -> int:
        """Which of ``CLIPS`` it plays: each eleventh title one of the larger."""
        turn, small = divmod(self.number, 11)
        return 0 if small else 1 + turn % (len(CLIPS) - 1)

    def nfo(self) -> str:
        """The file Jellyfin and Emby read its details from."""
        kind = "movie" if self.media_type is MediaType.MOVIE else "tvshow"
        return (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
            f"<{kind}><title>{self.name}</title><year>{self.year}</year>"
            f"<premiered>{self.year}-06-01</premiered><genre>{self.genre}</genre>"
            f"<mpaa>{self.rating}</mpaa><tag>{self.tag}</tag>"
            f"<rating>{5 + self.number % 4}</rating>"
            f"<criticrating>{50 + self.number % 40}</criticrating>"
            f'<uniqueid type="tmdb" default="true">{FIRST_TMDB_ID + self.number}'
            f"</uniqueid></{kind}>\n"
        )


@dataclass(frozen=True, slots=True)
class MediaLibrary:
    """One library every server is given."""

    name: str
    media_type: MediaType
    titles: tuple[Title, ...]

    @property
    def server_path(self) -> str:
        """Where the servers see its folder."""
        return f"{SERVER_MEDIA}/{self.name}"

    def of_genre(self, genre: str) -> int:
        """How many of its titles are of *genre*."""
        return sum(title.genre == genre for title in self.titles)


def _titles(media_type: MediaType, name: str, count: int, first: int) -> MediaLibrary:
    return MediaLibrary(
        f"{name}s",
        media_type,
        tuple(
            Title(media_type, f"{name} {number:03}", number)
            for number in range(first, first + count)
        ),
    )


LIBRARIES = (
    _titles(MediaType.MOVIE, "Movie", MOVIES, 0),
    _titles(MediaType.MOVIE, "Film", FILMS, MOVIES),
    _titles(MediaType.SHOW, "Show", SHOWS, 0),
)


def _files(title: Title) -> Sequence[str]:
    """The videos of a title, within its folder."""
    if title.media_type is MediaType.MOVIE:
        return (f"{title.folder}.mkv",)
    return [
        f"Season {season:02}/{title.name} S{season:02}E{episode:02}.mkv"
        for season in range(1, SEASONS + 1)
        for episode in range(1, EPISODES + 1)
    ]


def _padding(length: int) -> bytes:
    """A Matroska element of *length* bytes that players skip."""
    return b"\xec" + (0x4000 | length).to_bytes(2) + bytes(length)


def write_media(ffmpeg: Path, root: Path, clips: Path) -> None:
    """Write every library's folder into *root*, its videos made from *clips*.

    Plex takes a file of the size and first bytes of one it knows for that file,
    moved, and joins their titles. Padding gives each video a size of its own.
    """
    clips.mkdir(parents=True)
    subtitle = clips / "subtitle.srt"
    subtitle.write_text(_SUBTITLE)
    videos: list[bytes] = []
    for number, clip in enumerate(CLIPS):
        video = clips / f"{number}.mkv"
        subprocess.run(
            [ffmpeg, "-v", "error", *clip.arguments(subtitle), video], check=True
        )
        videos.append(video.read_bytes())
    lengths = count()
    for library in LIBRARIES:
        for title in library.titles:
            folder = root / library.name / title.folder
            for name in _files(title):
                file = folder / name
                file.parent.mkdir(parents=True, exist_ok=True)
                file.write_bytes(videos[title.clip] + _padding(next(lengths)))
            movie = title.media_type is MediaType.MOVIE
            (folder / ("movie.nfo" if movie else "tvshow.nfo")).write_text(title.nfo())
