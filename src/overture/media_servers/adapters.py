"""Normalized media-server adapter contracts."""

lazy import re
lazy from collections.abc import Iterable, Sequence
lazy from dataclasses import dataclass, field
lazy from datetime import date, datetime
lazy from typing import Self

lazy from overture.domain import (
    CollectionFiltering,
    CollectionMode,
    CollectionOrder,
    MediaType,
    TermKind,
)
lazy from overture.utils.hashing import text_digest

MAX_SEASONS_PER_SHOW = 1000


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


#: Each language with its ISO-639 codes.
_LANGUAGE_CODES: frozendict[str, str] = frozendict(
    {
        "Arabic": "ar ara",
        "Basque": "eu eus baq",
        "Bengali": "bn ben",
        "Bulgarian": "bg bul",
        "Catalan": "ca cat",
        "Chinese": "zh zho chi",
        "Croatian": "hr hrv",
        "Czech": "cs ces cze",
        "Danish": "da dan",
        "Dutch": "nl nld dut",
        "English": "en eng",
        "Estonian": "et est",
        "Filipino": "fil",
        "Finnish": "fi fin",
        "French": "fr fra fre",
        "Galician": "gl glg",
        "German": "de deu ger",
        "Greek": "el ell gre",
        "Hebrew": "he heb",
        "Hindi": "hi hin",
        "Hungarian": "hu hun",
        "Icelandic": "is isl ice",
        "Indonesian": "id ind",
        "Irish": "ga gle",
        "Italian": "it ita",
        "Japanese": "ja jpn",
        "Kannada": "kn kan",
        "Korean": "ko kor",
        "Latin": "la lat",
        "Latvian": "lv lav",
        "Lithuanian": "lt lit",
        "Malay": "ms msa may",
        "Malayalam": "ml mal",
        "Marathi": "mr mar",
        "Norwegian": "no nor nb nob nn nno",
        "Persian": "fa fas per",
        "Polish": "pl pol",
        "Portuguese": "pt por",
        "Punjabi": "pa pan",
        "Romanian": "ro ron rum",
        "Russian": "ru rus",
        "Serbian": "sr srp",
        "Slovak": "sk slk slo",
        "Slovenian": "sl slv",
        "Spanish": "es spa",
        "Swedish": "sv swe",
        "Tagalog": "tl tgl",
        "Tamil": "ta tam",
        "Telugu": "te tel",
        "Thai": "th tha",
        "Turkish": "tr tur",
        "Ukrainian": "uk ukr",
        "Urdu": "ur urd",
        "Vietnamese": "vi vie",
        "Welsh": "cy cym wel",
    }
)
_LANGUAGE_NAMES: frozendict[str, str] = frozendict(
    {code: name for name, codes in _LANGUAGE_CODES.items() for code in codes.split()}
)
_UNKNOWN_LANGUAGES = frozenset({"und", "undetermined", "unknown", "zxx"})
#: The codecs whose name is not their identifier in capitals.
_CODEC_LABELS: frozendict[str, str] = frozendict(
    {
        "ac-3": "AC3",
        "av01": "AV1",
        "avc": "H.264",
        "avc1": "H.264",
        "dca": "DTS",
        "dca-ma": "DTS",
        "dts-hd": "DTS",
        "dvb_subtitle": "DVB",
        "dvd_subtitle": "VOBSUB",
        "dvdsub": "VOBSUB",
        "ec-3": "EAC3",
        "eia_608": "CC",
        "eia_708": "CC",
        "h264": "H.264",
        "h265": "HEVC",
        "hdmv_pgs_subtitle": "PGS",
        "hvc1": "HEVC",
        "mpeg2": "MPEG-2",
        "mpeg2video": "MPEG-2",
        "mpeg4": "MPEG-4",
        "msmpeg4v3": "MPEG-4",
        "opus": "Opus",
        "pgssub": "PGS",
        "subrip": "SRT",
        "truehd": "TrueHD",
        "tx3g": "MOV_TEXT",
        "vc1": "VC-1",
        "vorbis": "Vorbis",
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


#: What a server's labels for a stream say of it, such as a profile, a colour
#: transfer or the title it shows. ``DOVI`` is Jellyfin's Dolby Vision, and
#: ``smpte2084`` and ``arib-std-b67`` are the transfers of HDR10 and HLG.
_DOLBY_VISION = re.compile(r"\bdovi|dolby ?vision")
_HDR10_PLUS = re.compile(r"hdr10(\+|plus)")
_HDR = re.compile(r"hdr|\bhlg\b|hyperloggamma|smpte2084|arib-std-b67")


@dataclass(slots=True)
class StreamMetadata:
    """What the video, audio and subtitles of a title's files or episodes are."""

    #: Every value of each of :data:`~overture.domain.STREAM_KINDS`, as Plex
    #: names resolutions and Overture names the rest.
    terms: dict[TermKind, set[str]] = field(default_factory=dict[TermKind, set[str]])
    hdr: bool = False
    dolby_vision: bool = False
    hdr10_plus: bool = False
    atmos: bool = False
    #: The size and bitrate of a movie's largest file.
    file_size_bytes: int | None = None
    bitrate_kbps: int | None = None

    def add(self, kind: TermKind, value: str | None) -> None:
        """Note a value the files come in, where the server names one."""
        if value:
            self.terms.setdefault(kind, set()).add(value)

    def record(
        self,
        kind: str,
        *,
        codec: str | None,
        language: str | None = None,
        layout: str | None = None,
        labels: Iterable[str | None] = (),
    ) -> None:
        """Note one ``video``, ``audio`` or ``subtitle`` stream; others say nothing."""
        name = stream_codec_label(codec)
        text = " ".join(filter(None, labels)).casefold()
        match kind:
            case "video":
                self.add(TermKind.VIDEO_CODEC, name)
                dolby_vision = bool(_DOLBY_VISION.search(text))
                self.dolby_vision |= dolby_vision
                self.hdr10_plus |= bool(_HDR10_PLUS.search(text))
                self.hdr |= dolby_vision or bool(_HDR.search(text))
            case "audio":
                self.add(TermKind.AUDIO_CODEC, name)
                self.add(TermKind.AUDIO_LANGUAGE, language)
                self.add(TermKind.AUDIO_LAYOUT, layout)
                self.atmos |= "atmos" in text
            case "subtitle":
                self.add(TermKind.SUBTITLE_CODEC, name)
                self.add(TermKind.SUBTITLE_LANGUAGE, language)
            case _:
                pass

    def merge(self, other: StreamMetadata) -> None:
        """Add what the streams of another episode are."""
        for kind, values in other.terms.items():
            self.terms.setdefault(kind, set()).update(values)
        self.hdr |= other.hdr
        self.dolby_vision |= other.dolby_vision
        self.hdr10_plus |= other.hdr10_plus
        self.atmos |= other.atmos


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
    #: What a movie's versions or a show's episodes are, ``None`` when the
    #: server says nothing of them.
    streams: StreamMetadata | None = None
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
class PlacedCollection:
    """A collection just made or found on the media server."""

    id: str
    #: The server's folder for it, where Jellyfin reads its theme.
    path: str | None = None
    smart: bool = False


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
