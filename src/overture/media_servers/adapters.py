"""Normalized media-server adapter contracts."""

lazy from collections.abc import Callable, Sequence
lazy from dataclasses import dataclass, field
lazy from datetime import date, datetime
lazy from pathlib import PurePath, PurePosixPath, PureWindowsPath
lazy from typing import Protocol, Self

lazy from overture.domain import (
    CollectionFiltering,
    CollectionMode,
    CollectionOrder,
    MediaType,
    TermKind,
)
lazy from overture.utils.hashing import text_digest

MAX_SEASONS_PER_SHOW = 1000


class ItemIdentity(Protocol):
    """What a server needs to find its copy of a library item."""

    @property
    def media_type(self) -> MediaType:
        """Whether the item is a movie or a show."""
        ...

    @property
    def title(self) -> str:
        """The item's title."""
        ...

    @property
    def tmdb_id(self) -> int | None:
        """The item's TMDB ID, if known."""
        ...

    @property
    def tvdb_id(self) -> int | None:
        """The item's TVDB ID, if known."""
        ...

    @property
    def imdb_id(self) -> str | None:
        """The item's IMDb ID, if known."""
        ...


def server_path(path: str) -> PurePath:
    """Interpret a server path by its syntax, independent of Overture's OS."""
    return PureWindowsPath(path) if "\\" in path else PurePosixPath(path)


def image_version(ref: str | None) -> str | None:
    """Name the image a server shows by its link, without revealing the link.

    ``None`` when the server shows none. The name changes whenever the link
    does, so a browser fetches a replaced image again.
    """
    return text_digest(ref, 16) if ref else None


def video_resolution(width: int | None) -> str | None:
    """Name a frame width as Plex names resolutions, so criteria match alike."""
    if not width:
        return None
    for minimum, name in ((3200, "4k"), (1700, "1080"), (1100, "720"), (700, "480")):
        if width >= minimum:
            return name
    return "sd"


_LANGUAGE_NAMES: frozendict[str, str] = frozendict(
    {
        "ar": "Arabic",
        "ara": "Arabic",
        "bg": "Bulgarian",
        "bul": "Bulgarian",
        "bn": "Bengali",
        "ben": "Bengali",
        "ca": "Catalan",
        "cat": "Catalan",
        "cs": "Czech",
        "ces": "Czech",
        "cze": "Czech",
        "da": "Danish",
        "dan": "Danish",
        "de": "German",
        "deu": "German",
        "ger": "German",
        "el": "Greek",
        "ell": "Greek",
        "gre": "Greek",
        "en": "English",
        "eng": "English",
        "es": "Spanish",
        "spa": "Spanish",
        "et": "Estonian",
        "est": "Estonian",
        "eu": "Basque",
        "eus": "Basque",
        "baq": "Basque",
        "fa": "Persian",
        "fas": "Persian",
        "per": "Persian",
        "fi": "Finnish",
        "fin": "Finnish",
        "fr": "French",
        "fra": "French",
        "fre": "French",
        "ga": "Irish",
        "gle": "Irish",
        "gl": "Galician",
        "glg": "Galician",
        "he": "Hebrew",
        "heb": "Hebrew",
        "hi": "Hindi",
        "hin": "Hindi",
        "hr": "Croatian",
        "hrv": "Croatian",
        "hu": "Hungarian",
        "hun": "Hungarian",
        "id": "Indonesian",
        "ind": "Indonesian",
        "is": "Icelandic",
        "isl": "Icelandic",
        "ice": "Icelandic",
        "it": "Italian",
        "ita": "Italian",
        "ja": "Japanese",
        "jpn": "Japanese",
        "kn": "Kannada",
        "kan": "Kannada",
        "ko": "Korean",
        "kor": "Korean",
        "la": "Latin",
        "lat": "Latin",
        "lt": "Lithuanian",
        "lit": "Lithuanian",
        "lv": "Latvian",
        "lav": "Latvian",
        "ml": "Malayalam",
        "mal": "Malayalam",
        "mr": "Marathi",
        "mar": "Marathi",
        "ms": "Malay",
        "msa": "Malay",
        "may": "Malay",
        "nl": "Dutch",
        "nld": "Dutch",
        "dut": "Dutch",
        "no": "Norwegian",
        "nor": "Norwegian",
        "nb": "Norwegian",
        "nob": "Norwegian",
        "nn": "Norwegian",
        "nno": "Norwegian",
        "pa": "Punjabi",
        "pan": "Punjabi",
        "pl": "Polish",
        "pol": "Polish",
        "pt": "Portuguese",
        "por": "Portuguese",
        "ro": "Romanian",
        "ron": "Romanian",
        "rum": "Romanian",
        "ru": "Russian",
        "rus": "Russian",
        "sk": "Slovak",
        "slk": "Slovak",
        "slo": "Slovak",
        "sl": "Slovenian",
        "slv": "Slovenian",
        "sr": "Serbian",
        "srp": "Serbian",
        "sv": "Swedish",
        "swe": "Swedish",
        "ta": "Tamil",
        "tam": "Tamil",
        "te": "Telugu",
        "tel": "Telugu",
        "th": "Thai",
        "tha": "Thai",
        "tl": "Tagalog",
        "tgl": "Tagalog",
        "fil": "Filipino",
        "tr": "Turkish",
        "tur": "Turkish",
        "uk": "Ukrainian",
        "ukr": "Ukrainian",
        "ur": "Urdu",
        "urd": "Urdu",
        "vi": "Vietnamese",
        "vie": "Vietnamese",
        "cy": "Welsh",
        "cym": "Welsh",
        "wel": "Welsh",
        "zh": "Chinese",
        "zho": "Chinese",
        "chi": "Chinese",
    }
)
_UNKNOWN_LANGUAGES = frozenset({"und", "undetermined", "unknown", "zxx"})
_CODEC_LABELS: frozendict[str, str] = frozendict(
    {
        "aac": "AAC",
        "ac-3": "AC3",
        "ac3": "AC3",
        "alac": "ALAC",
        "ass": "ASS",
        "av01": "AV1",
        "av1": "AV1",
        "avc": "H.264",
        "avc1": "H.264",
        "dca": "DTS",
        "dca-ma": "DTS",
        "dts": "DTS",
        "dts-hd": "DTS",
        "dvb_subtitle": "DVB",
        "dvd_subtitle": "VOBSUB",
        "dvdsub": "VOBSUB",
        "eac3": "EAC3",
        "ec-3": "EAC3",
        "eia_608": "CC",
        "eia_708": "CC",
        "flac": "FLAC",
        "h264": "H.264",
        "h265": "HEVC",
        "hdmv_pgs_subtitle": "PGS",
        "hevc": "HEVC",
        "hvc1": "HEVC",
        "mlp": "MLP",
        "mov_text": "MOV_TEXT",
        "mp2": "MP2",
        "mp3": "MP3",
        "mpeg2": "MPEG-2",
        "mpeg2video": "MPEG-2",
        "mpeg4": "MPEG-4",
        "msmpeg4v3": "MPEG-4",
        "opus": "Opus",
        "pgs": "PGS",
        "pgssub": "PGS",
        "srt": "SRT",
        "ssa": "SSA",
        "subrip": "SRT",
        "truehd": "TrueHD",
        "tx3g": "MOV_TEXT",
        "vc1": "VC-1",
        "vobsub": "VOBSUB",
        "vorbis": "Vorbis",
        "vp8": "VP8",
        "vp9": "VP9",
        "vtt": "WebVTT",
        "webvtt": "WebVTT",
    }
)
_LAYOUT_NAMES: frozendict[str, str] = frozendict(
    {
        "1.0": "Mono",
        "mono": "Mono",
        "2.0": "Stereo",
        "stereo": "Stereo",
        "quad": "Quad",
    }
)
_CHANNEL_LAYOUTS: frozendict[int, str] = frozendict(
    {1: "Mono", 2: "Stereo", 3: "2.1", 4: "Quad", 6: "5.1", 8: "7.1"}
)


def stream_language_label(
    name: str | None = None, code: str | None = None
) -> str | None:
    """Return a stream language's English name, from its ISO-639 *code* first.

    Plex names a language in its server's own language while Jellyfin and
    Emby give the code, so the code names it alike on every server; *name*
    serves a code the table lacks.
    """
    raw = (code or "").strip()
    primary = raw.split("-", 1)[0].casefold()
    if primary in _LANGUAGE_NAMES:
        return _LANGUAGE_NAMES[primary]
    cleaned = (name or "").strip()
    if cleaned and cleaned.casefold() not in _UNKNOWN_LANGUAGES:
        return _LANGUAGE_NAMES.get(cleaned.casefold(), cleaned)
    if not raw or primary in _UNKNOWN_LANGUAGES:
        return None
    return raw


def stream_codec_label(codec: str | None) -> str | None:
    """Return the canonical display name for a stream *codec*."""
    cleaned = (codec or "").strip()
    if not cleaned:
        return None
    folded = cleaned.casefold()
    if folded.startswith("pcm_"):
        return "PCM"
    return _CODEC_LABELS.get(folded, cleaned.upper())


def audio_layout_label(layout: str | None, channels: int | None = None) -> str | None:
    """Return a canonical audio channel layout label such as ``Stereo`` or ``5.1``."""
    cleaned = (layout or "").strip()
    if cleaned:
        base = cleaned.split("(", 1)[0].strip()
        if base:
            return _LAYOUT_NAMES.get(base.casefold(), base)
    if channels is not None and channels > 0:
        return _CHANNEL_LAYOUTS.get(channels, f"{channels}.0")
    return None


@dataclass(slots=True)
class StreamMetadata:
    """Accumulated technical stream metadata across a title's files or episodes."""

    audio_languages: set[str] = field(default_factory=set[str])
    subtitle_languages: set[str] = field(default_factory=set[str])
    video_codecs: set[str] = field(default_factory=set[str])
    audio_codecs: set[str] = field(default_factory=set[str])
    subtitle_codecs: set[str] = field(default_factory=set[str])
    audio_layouts: set[str] = field(default_factory=set[str])
    hdr: bool = False
    dolby_vision: bool = False
    hdr10_plus: bool = False
    atmos: bool = False
    file_size_bytes: int | None = None
    bitrate_kbps: int | None = None
    seen_media: bool = False

    def merge(self, other: StreamMetadata) -> None:
        """Merge another item's or episode's stream facts into this set."""
        self.audio_languages |= other.audio_languages
        self.subtitle_languages |= other.subtitle_languages
        self.video_codecs |= other.video_codecs
        self.audio_codecs |= other.audio_codecs
        self.subtitle_codecs |= other.subtitle_codecs
        self.audio_layouts |= other.audio_layouts
        self.hdr = self.hdr or other.hdr
        self.dolby_vision = self.dolby_vision or other.dolby_vision
        self.hdr10_plus = self.hdr10_plus or other.hdr10_plus
        self.atmos = self.atmos or other.atmos
        self.seen_media = self.seen_media or other.seen_media

    def apply_to(self, item: ServerItem, *, movie: bool) -> None:
        """Write extracted stream facts onto *item*."""
        item.audio_languages = tuple(sorted(self.audio_languages))
        item.subtitle_languages = tuple(sorted(self.subtitle_languages))
        item.video_codecs = tuple(sorted(self.video_codecs))
        item.audio_codecs = tuple(sorted(self.audio_codecs))
        item.subtitle_codecs = tuple(sorted(self.subtitle_codecs))
        item.audio_layouts = tuple(sorted(self.audio_layouts))
        if self.seen_media:
            item.hdr = self.hdr
            item.dolby_vision = self.dolby_vision
            item.hdr10_plus = self.hdr10_plus
            item.atmos = self.atmos
        if movie:
            item.file_size_bytes = self.file_size_bytes
            item.bitrate_kbps = self.bitrate_kbps


@dataclass(slots=True, frozen=True)
class ServerSection:
    """One movie or show library on the media server."""

    #: The server's own key, which only its provider uses.
    key: str
    title: str
    media_type: MediaType
    #: Overture's ID of the library, which names the server as well; the
    #: provider sets it from *key*.
    library_id: str = ""


@dataclass(slots=True, frozen=True)
class ServerWebLinks:
    """Where the server's web app opens an item or a collection.

    ``{id}`` in each stands for the item's or collection's server ID.
    """

    item: str
    collection: str


@dataclass(slots=True, frozen=True)
class ServerTheme:
    """One theme song the media server plays for an item.

    Plex keeps its own copy and serves it at *url*; Jellyfin and Emby play the
    file at *path*.
    """

    id: str
    title: str = "theme"
    path: str | None = None
    url: str | None = None
    duration: float | None = None


@dataclass(slots=True, frozen=True)
class ServerSeason:
    """Complete provider season snapshot; absent IDs clear stored references."""

    num: int
    title: str | None = None
    episode_count: int = 0
    poster_url: str | None = None
    server_item_id: str | None = None


@dataclass(slots=True)
class ServerItem:
    """Standardized representation of an item across any media server."""

    id: str
    title: str
    year: int | None
    guids: dict[str, str]
    media_type: MediaType
    poster_url: str | None
    background_url: str | None
    #: Overture's ID of the library listing it.
    library_id: str = ""
    #: Where Overture sees the item's folder.
    folder_path: str | None = None
    #: The people credited in it, by :data:`~overture.domain.CREDIT_KINDS`.
    credits: dict[TermKind, tuple[str, ...]] = field(
        default_factory=dict[TermKind, tuple[str, ...]]
    )
    #: Metadata version of a title listed without its credits; the sync
    #: fetches them only when this differs from the stored version.
    credits_etag: str | None = None
    sort_title: str | None = None
    studio: str | None = None
    genres: tuple[str, ...] = ()
    countries: tuple[str, ...] = ()
    labels: tuple[str, ...] = ()
    content_rating: str | None = None
    edition: str | None = None
    #: Every resolution its video comes in, named as Plex names them: a
    #: movie's versions, a show's episodes.
    resolutions: tuple[str, ...] = ()
    audio_languages: tuple[str, ...] = ()
    subtitle_languages: tuple[str, ...] = ()
    video_codecs: tuple[str, ...] = ()
    audio_codecs: tuple[str, ...] = ()
    subtitle_codecs: tuple[str, ...] = ()
    audio_layouts: tuple[str, ...] = ()
    hdr: bool | None = None
    dolby_vision: bool | None = None
    hdr10_plus: bool | None = None
    atmos: bool | None = None
    file_size_bytes: int | None = None
    bitrate_kbps: int | None = None
    critic_rating: float | None = None
    audience_rating: float | None = None
    user_rating: float | None = None
    duration_seconds: int | None = None
    plays: int | None = None
    last_played_at: datetime | None = None
    unplayed: bool | None = None
    in_progress: bool | None = None
    release_date: date | None = None
    #: How many versions (files) of a movie the server holds, where it says.
    versions: int | None = None
    server_added_at: datetime | None = None
    server_updated_at: datetime | None = None
    seasons: list[ServerSeason] = field(default_factory=list[ServerSeason])


@dataclass(slots=True, frozen=True)
class ServerCollection:
    """One collection on the media server and the items it holds.

    ``media_type`` and ``library_id`` are ``None`` when the server keeps
    collections outside its libraries (Jellyfin); the sync takes them from the
    members instead.
    """

    id: str
    title: str
    member_ids: tuple[str, ...]
    media_type: MediaType | None = None
    library_id: str | None = None
    summary: str | None = None
    sort_title: str | None = None
    smart: bool = False
    collection_mode: CollectionMode | None = None
    order_type: CollectionOrder | None = None
    collection_filtering: CollectionFiltering | None = None
    thumb_url: str | None = None
    art_url: str | None = None
    theme_id: str | None = None
    #: The TMDB collection ID the server names, such as a Jellyfin BoxSet's.
    tmdb_id: int | None = None
    #: The server's folder for the collection, where Jellyfin reads its theme.
    path: str | None = None
    added_at: datetime | None = None


@dataclass(slots=True, frozen=True)
class CollectionDetails:
    """What a sync sends a server collection besides its members.

    A server keeps what it can: only Plex has modes, visibility and filtering.
    """

    title: str
    #: A value is written and locked; an empty one hands the field back to the
    #: server, unlocked.
    summary: str
    sort_title: str
    mode: CollectionMode
    order: CollectionOrder
    smart: bool
    visible_home: bool
    visible_shared: bool = False
    visible_library: bool = False
    filtering: CollectionFiltering | None = None
    #: It holds no members, as a separator: Plex keeps no hub for it, and its
    #: section's edits, which reach only collections with items, answer 404.
    empty: bool = False


@dataclass(slots=True, frozen=True)
class MemberChange:
    """What turns a server collection's members into the wanted ones."""

    #: The members it ends up with, in order.
    wanted: list[str]
    #: The wanted ones it lacks, in order.
    additions: list[str]
    removals: list[str]

    @classmethod
    def between(
        cls, current: Sequence[str], members: Sequence[str], *, append: bool
    ) -> Self:
        """Compare *members* with the *current* ones, which *append* keeps last."""
        held = set(current)
        wanted = list(dict.fromkeys([*members, *current] if append else members))
        kept = set(wanted)
        return cls(
            wanted=wanted,
            additions=[member for member in wanted if member not in held],
            removals=[member for member in current if member not in kept],
        )

    @property
    def write(self) -> MemberWrite:
        """What the collection holds once the change is made."""
        return MemberWrite(self.wanted, len(self.additions), len(self.removals))


@dataclass(slots=True, frozen=True)
class MemberWrite:
    """What a server collection holds after a membership write, and its changes."""

    #: The server's IDs of its members, in the order the write left them.
    held: list[str]
    #: How many members the write added and removed.
    added: int
    removed: int


@dataclass(slots=True)
class SyncItemResult:
    """Result of syncing one server item."""

    item_id: int | None
    media_type: MediaType
    visible_changed: bool = False
    created: bool = False
    #: What changed on an existing item, in words for the sync log.
    changes: tuple[str, ...] = ()
    #: Libraries the title was held in before, which its library may succeed.
    left_libraries: tuple[str, ...] = ()


#: Returns True once the caller wants the run to stop.
type SyncStopCheck = Callable[[], bool]


@dataclass(slots=True, frozen=True)
class ProviderImageRequest:
    """Provider-authenticated image request details."""

    url: str
    headers: dict[str, str]
    params: dict[str, str] | None = None
