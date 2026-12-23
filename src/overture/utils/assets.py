"""Pure local asset naming, classification, and validation helpers."""

lazy import re
lazy from pathlib import Path

lazy from overture.domain import ArtType, ServerType

SAVED_EXTENSIONS = (".jpg", ".png")
IMAGE_EXTENSIONS = {*SAVED_EXTENSIONS, ".jpeg"}
AUDIO_EXTENSIONS = {".mp3"}
THEME_FILENAME = "theme.mp3"
ITEM_ASSET_CANDIDATES: frozendict[str, tuple[str, ...]] = frozendict(
    {
        ArtType.POSTER: tuple(f"poster{ext}" for ext in SAVED_EXTENSIONS),
        ArtType.BACKGROUND: tuple(f"background{ext}" for ext in SAVED_EXTENSIONS),
        "theme": (THEME_FILENAME,),
    }
)

POSTER_MAX_RATIO = 0.85
BACKGROUND_MIN_RATIO = 1.20

_SEASON_FOLDER_RE = re.compile(
    r"(?:Season\s*(?P<num>\d+)|Specials|Season\s*Specials)",
    re.IGNORECASE,
)
#: The names Overture may write: an item's or season's image, or its theme.
_ASSET_NAME_RE = re.compile(
    r"(?:poster|background|Season\d{2}|season-specials-poster)\.(?:jpg|jpeg|png)"
    rf"|{re.escape(THEME_FILENAME)}",
    re.IGNORECASE,
)


def season_poster_filename(server: ServerType, season_num: int, ext: str) -> str:
    """Return the canonical season-poster filename for a kind of media server."""
    if season_num == 0:
        return f"season-specials-poster{ext}"
    if server is ServerType.PLEX:
        return f"Season{season_num:02d}{ext}"
    return f"poster{ext}"


def season_poster_candidates(server: ServerType, season_num: int) -> list[str]:
    """Return accepted season-poster filenames, preferred first."""
    if season_num == 0:
        stems = ["season-specials-poster"]
    else:
        stems = [f"Season{season_num:02d}", "poster", f"season{season_num:02d}-poster"]
        if server is not ServerType.PLEX:
            stems[:2] = "poster", stems[0]
    return [f"{stem}{ext}" for stem in stems for ext in SAVED_EXTENSIONS]


def parse_season_num(folder_name: str) -> int | None:
    """Parse a season number from a Sonarr-style season-folder name."""
    match = _SEASON_FOLDER_RE.fullmatch(folder_name.strip())
    if not match:
        return None
    number = match.group("num")
    return 0 if number is None else int(number)


def infer_art_type(width: int, height: int) -> ArtType | None:
    """Infer poster or background from image dimensions."""
    if not width or not height:
        return None
    ratio = width / height
    if ratio <= POSTER_MAX_RATIO:
        return ArtType.POSTER
    if ratio >= BACKGROUND_MIN_RATIO:
        return ArtType.BACKGROUND
    return None


def name_words(name: str | Path) -> frozenset[str]:
    """Return the lower-case words of a file name, leaving out its extension."""
    return frozenset(re.findall(r"[a-z0-9]+", Path(name).stem.casefold()))


def is_theme_file(name: str | Path) -> bool:
    """Return whether a file name says it is a theme, such as ``Theme Song.mp3``."""
    return Path(name).suffix.lower() in AUDIO_EXTENSIONS and "theme" in name_words(name)


def is_safe_asset_target(path: str | Path) -> bool:
    """Return whether a path uses an accepted managed-asset filename."""
    return _ASSET_NAME_RE.fullmatch(Path(path).name) is not None
