"""The catalog contract, shared with Overture by catalog_contract.py."""

lazy import json
lazy import re
lazy from collections.abc import Iterable
lazy from dataclasses import dataclass
lazy from datetime import datetime
lazy from pathlib import Path
lazy from typing import Any, Literal, ReadOnly, Required, TypedDict, TypeIs
lazy from urllib.parse import urlsplit

lazy from jsonschema import (
    Draft202012Validator,
    TypeChecker,
    ValidationError,
    validators,
)
lazy from jsonschema.protocols import Validator

type MediaType = Literal["movie", "show", "collection"]
type IdentityField = Literal["tmdb_id", "tvdb_id", "imdb_id"]
type CollectionPosterField = Literal[
    "poster_url_individual", "poster_url_matte", "poster_url_overlay"
]
type PosterField = Literal["poster_url", CollectionPosterField]
type ArtField = Literal[PosterField, "background_url"]


class SeasonEntry(TypedDict, closed=True):
    """The poster of one season of a show."""

    season_num: int
    poster_url: str


class Identifiers(TypedDict, total=False):
    """The identifiers a title is known to have."""

    tmdb_id: ReadOnly[int | None]
    tvdb_id: ReadOnly[int | None]
    imdb_id: ReadOnly[str | None]


class Identified(Identifiers):
    """What names a title: its media type and identifiers."""

    media_type: ReadOnly[MediaType]


class Entry(TypedDict, total=False, closed=True):
    """One movie, show or collection, as ``entry.schema.json`` accepts it.

    :func:`entry_fields` says which of the fields a media type carries.
    """

    media_type: Required[MediaType]
    title: Required[str]
    year: int | None
    tmdb_id: Required[int | None]
    tvdb_id: int | None
    imdb_id: str | None
    poster_url: str | None
    poster_url_individual: str | None
    poster_url_matte: str | None
    poster_url_overlay: str | None
    background_url: Required[str | None]
    seasons: list[SeasonEntry]
    youtube_id_overturedb: Required[str | None]
    youtube_id_themerrdb: Required[str | None]
    no_theme: Literal[True]


class BundleHeader(TypedDict):
    """When a published file was built, and from which commit."""

    generated_at: str
    source_revision: str


class CatalogHeader(BundleHeader):
    """The first line of the published catalog."""

    schema_version: int
    third_party_notices: str


SCHEMA_VERSION = 5
SCHEMA_DIR = Path(__file__).resolve().parent


@dataclass(frozen=True, slots=True)
class _ArtSource:
    """One art source and the shape of the links it serves.

    ``path`` matches every link form the source serves for one image (sizes,
    thumbnails, page and viewer links); ``canonical`` rebuilds the full-size
    image path from its named groups.
    """

    name: str
    label: str
    host: str
    aliases: frozenset[str]
    path: re.Pattern[str]
    canonical: str
    example: str
    catalog: bool = True
    #: The path of a smaller rendition, from the same groups and a ``size``.
    preview: str | None = None


_IMAGE_FILE = r"[^/]+\.(?:jpe?g|png)"
_ART_SOURCES = (
    _ArtSource(
        name="tmdb",
        label="TMDB",
        host="image.tmdb.org",
        aliases=frozenset(
            {"themoviedb.org", "www.themoviedb.org", "media.themoviedb.org"}
        ),
        # Every size (w342, w600_and_h900_bestv2, ...) is the same file.
        path=re.compile(rf"/t/p/[^/]+/(?P<file>{_IMAGE_FILE})", re.IGNORECASE),
        canonical="/t/p/original/{file}",
        example="https://image.tmdb.org/t/p/original/<file>.jpg",
        preview="/t/p/{size}/{file}",
    ),
    _ArtSource(
        name="tpdb",
        label="TPDb",
        host="theposterdb.com",
        aliases=frozenset({"www.theposterdb.com"}),
        path=re.compile(r"/(?:poster|api/assets)/(?P<id>[0-9]+)(?:/view)?/?"),
        canonical="/api/assets/{id}",
        example="https://theposterdb.com/api/assets/<id>",
    ),
    _ArtSource(
        name="fanart",
        label="fanart.tv",
        host="assets.fanart.tv",
        aliases=frozenset({"fanart.tv", "www.fanart.tv"}),
        # /preview/ serves a thumbnail of the /fanart/ original.
        path=re.compile(
            rf"/(?:fanart|preview)/(?P<file>(?:[^/]+/)*{_IMAGE_FILE})", re.IGNORECASE
        ),
        canonical="/fanart/{file}",
        example="https://assets.fanart.tv/fanart/<file>.jpg",
        preview="/preview/{file}",
    ),
    _ArtSource(
        name="tvdb",
        label="TVDB",
        host="artworks.thetvdb.com",
        aliases=frozenset({"thetvdb.com", "www.thetvdb.com"}),
        # A _t suffix or the _cache/ folder serves a thumbnail of the original.
        path=re.compile(
            r"/banners/(?:_cache/)?(?P<folder>(?:[^/]+/)*)"
            r"(?P<stem>[^/]+?)(?:_t)?(?P<ext>\.(?:jpe?g|png))",
            re.IGNORECASE,
        ),
        canonical="/banners/{folder}{stem}{ext}",
        example="https://artworks.thetvdb.com/banners/<path>.jpg",
        preview="/banners/{folder}{stem}_t{ext}",
    ),
    _ArtSource(
        name="plex",
        label="Plex",
        host="metadata-static.plex.tv",
        aliases=frozenset(),
        path=re.compile(rf"/(?P<file>(?:[^/]+/)*{_IMAGE_FILE})", re.IGNORECASE),
        canonical="/{file}",
        example="https://metadata-static.plex.tv/<path>.jpg",
    ),
    _ArtSource(
        name="mediux",
        label="Mediux",
        host="img.mediux.io",
        aliases=frozenset({"mediux.io", "www.mediux.io"}),
        # Only the original names its file type, which the resized copies of the
        # same image, such as /assets/w300/<id>.avif, do not tell.
        path=re.compile(
            r"/assets/original/(?P<id>[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})"
            r"(?P<ext>\.(?:jpe?g|png))"
        ),
        canonical="/assets/original/{id}{ext}",
        example="https://img.mediux.io/assets/original/<id>.jpg",
        preview="/assets/{size}/{id}.avif",
    ),
    _ArtSource(
        name="amazon",
        label="Amazon",
        host="m.media-amazon.com",
        aliases=frozenset({"images-na.ssl-images-amazon.com", "ia.media-imdb.com"}),
        # Size and crop modifiers sit between the id and the extension.
        path=re.compile(
            r"/images/M/(?P<id>[^/.]+)(?:\.[^/]*)?(?P<ext>\.(?:jpe?g|png))",
            re.IGNORECASE,
        ),
        canonical="/images/M/{id}{ext}",
        example="https://m.media-amazon.com/images/M/<id>.jpg",
        catalog=False,
    ),
    # Preset art no other source holds, published from data/presets/ to Pages.
    _ArtSource(
        name="overturedb",
        label="OvertureDB",
        host="autogitr.github.io",
        aliases=frozenset(),
        path=re.compile(
            r"/OvertureDB/presets/(?P<file>[a-z0-9]+(?:-[a-z0-9]+)*/"
            r"[a-z0-9]+(?:-[a-z0-9]+)*\.(?:jpg|png))"
        ),
        canonical="/OvertureDB/presets/{file}",
        example="https://autogitr.github.io/OvertureDB/presets/<preset>/<file>.jpg",
        catalog=False,
    ),
)
_ART_SOURCE_BY_HOST: frozendict[str, _ArtSource] = frozendict(
    {host: source for source in _ART_SOURCES for host in (source.host, *source.aliases)}
)
#: Hosts of the art sources catalog entries may link to.
ART_HOSTS: frozenset[str] = frozenset(
    source.host for source in _ART_SOURCES if source.catalog
)
#: Width-to-height ratios artwork must match, by art type.
ASPECT_RATIOS: frozendict[str, float] = frozendict(
    {
        "poster": 2 / 3,
        "background": 16 / 9,
    }
)
#: How far, as a fraction of the target ratio, artwork may be off: it absorbs
#: rounding in fractional resolutions, not off-spec art.
ASPECT_TOLERANCE = 0.01
#: The shortest and longest theme OvertureDB takes, in seconds: a shorter one
#: is a sting rather than a theme, and a longer one a soundtrack.
THEME_SECONDS_RANGE: tuple[int, int] = (20, 600)
#: How each art source is named to people, by its name.
ART_SOURCE_LABELS: frozendict[str, str] = frozendict(
    {source.name: source.label for source in _ART_SOURCES}
)


def _art_source_of(url: str) -> _ArtSource | None:
    try:
        hostname = urlsplit(url.strip()).hostname
    except ValueError:
        return None
    return _ART_SOURCE_BY_HOST.get((hostname or "").rstrip("."))


_UNSAFE_URL_CHARACTER = re.compile(r"[\x00-\x20\x7f\\]")


def has_unsafe_url_characters(url: str) -> bool:
    """Whether *url* holds a space, a control character or a backslash.

    None belongs in a URL, and each is read differently by different parsers.
    """
    return _UNSAFE_URL_CHARACTER.search(url) is not None


def art_source(url: str) -> str | None:
    """Return the name of the known art source a link points at, if any."""
    source = _art_source_of(url)
    return source.name if source else None


def _image_groups(source: _ArtSource, path: str) -> dict[str, str]:
    """Return the named groups of the image *path* names on *source*."""
    match = source.path.fullmatch(path)
    if match is None:
        raise ValueError(
            f"{source.label} artwork links must point at an image, "
            f"like {source.example}"
        )
    groups: dict[str, str] = match.groupdict()
    return groups


def canonical_art_url(url: str) -> str:
    """Return the one canonical form of an artwork link.

    A link to a known art source, in any form it serves an image under
    (resized, thumbnail, alias host, viewer or page link), becomes that
    image's full-size URL on the source's own host over HTTPS. Links to other
    hosts are returned unchanged once they pass the general checks.

    Raises:
        ValueError: When the link is not a usable http(s) URL, or points at
            a known art source without naming one of its images.
    """
    url = url.strip()
    if has_unsafe_url_characters(url):
        raise ValueError("Artwork link must not contain spaces or backslashes")
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError as exc:
        raise ValueError("Artwork link is not a valid URL") from exc
    if parts.scheme.lower() not in {"http", "https"} or not parts.hostname:
        raise ValueError("Artwork link must be an http(s) URL")
    if parts.username is not None or parts.password is not None:
        raise ValueError("Artwork link must not contain credentials")
    source = _ART_SOURCE_BY_HOST.get(parts.hostname.rstrip("."))
    if source is None:
        return url
    if port not in {None, 80, 443}:
        raise ValueError(f"{source.label} artwork links must use the standard port")
    groups = _image_groups(source, parts.path)
    return f"https://{source.host}{source.canonical.format_map(groups)}"


def preview_art_url(url: str, *, size: str) -> str | None:
    """Return a smaller rendition of an artwork link, when its source serves one.

    *size* names the rendition as the source does, for those that serve several
    (TMDB's ``w342``, Mediux's ``w300``); others serve one and ignore it.
    """
    source = _art_source_of(url)
    if source is None or source.preview is None:
        return None
    groups = _image_groups(source, urlsplit(canonical_art_url(url)).path)
    return f"https://{source.host}" + source.preview.format_map(
        {**groups, "size": size}
    )


def catalog_art_url(url: str) -> str:
    """Return the canonical form of an artwork link the catalog accepts.

    Raises:
        ValueError: When the link is unusable or its source is not one the
            catalog links to.
    """
    canonical = canonical_art_url(url)
    source = _art_source_of(canonical)
    if source is None or not source.catalog:
        *others, last = (item.label for item in _ART_SOURCES if item.catalog)
        raise ValueError(f"Artwork must come from {', '.join(others)} or {last}")
    return canonical


def check_catalog_art_url(url: str) -> None:
    """Require *url* to be the canonical link of catalog artwork.

    Raises:
        ValueError: When it is not, naming the canonical form when one exists.
    """
    canonical = catalog_art_url(url)
    if canonical != url:
        raise ValueError(f"Artwork link must use its canonical form {canonical}")


def theme_length_problem(seconds: int) -> str | None:
    """Why OvertureDB refuses a theme *seconds* long, or None when it takes it."""
    shortest, longest = THEME_SECONDS_RANGE
    if shortest <= seconds <= longest:
        return None
    return (
        f"{seconds} seconds long; OvertureDB takes themes of "
        f"{shortest} seconds to {longest // 60} minutes"
    )


def consistent_poster_problem(url: str) -> str | None:
    """Why *url* cannot be a consistent collection poster, or None when it can."""
    if art_source(url) in CONSISTENT_POSTER_SOURCES:
        return None
    labels = " or ".join(
        source.label
        for source in _ART_SOURCES
        if source.name in CONSISTENT_POSTER_SOURCES
    )
    return f"upload consistent posters to {labels}"


def _schema(name: str) -> dict[str, Any]:
    return json.loads((SCHEMA_DIR / name).read_text())


ENTRY_SCHEMA = _schema("entry.schema.json")
CATALOG_SCHEMA = _schema("catalog.schema.json")
Draft202012Validator.check_schema(ENTRY_SCHEMA)
Draft202012Validator.check_schema(CATALOG_SCHEMA)

_ENTRY_FIELDS: dict[str, Any] = ENTRY_SCHEMA["properties"]
#: An 11-character YouTube video ID, as entries store it.
YOUTUBE_ID_PATTERN = re.compile(_ENTRY_FIELDS["youtube_id_overturedb"]["pattern"])
#: An IMDb title ID, as entries store it.
IMDB_ID_PATTERN = re.compile(_ENTRY_FIELDS["imdb_id"]["pattern"])
#: The earliest and latest release year an entry may have.
YEAR_RANGE: tuple[int, int] = (
    _ENTRY_FIELDS["year"]["minimum"],
    _ENTRY_FIELDS["year"]["maximum"],
)
#: The longest title an entry may have.
TITLE_MAX_LENGTH: int = _ENTRY_FIELDS["title"]["maxLength"]
#: The largest TMDB or TVDB ID an entry may have.
MAX_EXTERNAL_ID: int = _ENTRY_FIELDS["tmdb_id"]["maximum"]
#: The fields that identify an entry within its media type, most preferred first.
IDENTITY_FIELDS: tuple[IdentityField, ...] = ("tmdb_id", "tvdb_id", "imdb_id")

type Identity = tuple[MediaType, IdentityField, str | int]

#: The folder under ``data/`` each media type's entries live in.
ENTRY_FOLDERS: frozendict[MediaType, str] = frozendict(
    {"movie": "movies", "show": "shows", "collection": "collections"}
)


def entry_fields(media_type: str) -> tuple[str, ...]:
    """Return the fields an entry of *media_type* carries, in schema order."""
    required = set(ENTRY_SCHEMA["required"])
    for rule in ENTRY_SCHEMA["allOf"]:
        condition = rule.get("if", {}).get("properties", {}).get("media_type", {})
        if condition.get("const") == media_type:
            required.update(rule["then"].get("required", ()))
    return tuple(name for name in _ENTRY_FIELDS if name in required)


#: Fields an entry of each media type may carry beyond the ones it requires.
OPTIONAL_ENTRY_FIELDS: frozendict[str, tuple[str, ...]] = frozendict(
    {
        "movie": ("no_theme",),
        "show": ("no_theme",),
        "collection": ("no_theme",),
    }
)
#: The poster fields a collection entry carries, in schema order.
COLLECTION_POSTER_FIELDS: tuple[CollectionPosterField, ...] = (
    "poster_url_individual",
    "poster_url_matte",
    "poster_url_overlay",
)
#: The poster fields an entry may carry, in schema order.
POSTER_FIELDS: tuple[PosterField, ...] = ("poster_url", *COLLECTION_POSTER_FIELDS)
#: The top-level artwork link fields an entry may carry, in schema order.
ART_FIELDS: tuple[ArtField, ...] = (*POSTER_FIELDS, "background_url")
#: The collection poster fields that follow a shared layout across collections.
CONSISTENT_POSTER_FIELDS: tuple[CollectionPosterField, ...] = (
    "poster_url_matte",
    "poster_url_overlay",
)
#: The art sources a consistent collection poster may be uploaded to, preferred
#: first: a layout shared across collections needs a source anyone can add to.
CONSISTENT_POSTER_SOURCES = ("tmdb", "tpdb")

#: The issue form that contributes one entry of each media type.
ISSUE_FORMS: frozendict[str, str] = frozendict(
    {"movie": "movie.yml", "show": "show.yml", "collection": "collection.yml"}
)
#: The issue form field each entry field fills; ``seasons`` takes one
#: ``season_num=url`` line per season poster.
ISSUE_FORM_FIELDS: frozendict[str, str] = frozendict(
    {
        "title": "item_title",
        "year": "year",
        "tmdb_id": "tmdb_id",
        "tvdb_id": "tvdb_id",
        "imdb_id": "imdb_id",
        "poster_url": "poster_url",
        "poster_url_individual": "poster_url_individual",
        "poster_url_matte": "poster_url_matte",
        "poster_url_overlay": "poster_url_overlay",
        "background_url": "background_url",
        "seasons": "season_posters",
        "youtube_id_overturedb": "youtube_id",
        "no_theme": "no_theme",
    }
)


def entry_file_stem(entry: Identifiers) -> str:
    """Return the name of an entry's file without ``.json``, such as ``tmdb-603``.

    Entries are named after their most preferred identifier.

    Raises:
        ValueError: When the entry has no identifier to name it after.
    """
    for field in IDENTITY_FIELDS:
        if (value := entry.get(field)) is not None:
            return f"{field.removesuffix('_id')}-{value}"
    raise ValueError("An entry needs a TMDB, TVDB or IMDb ID to be named after")


def parse_entry_file_stem(stem: str) -> tuple[str, str | int]:
    """Return the ``(field, value)`` identity an entry file stem names.

    Raises:
        ValueError: When *stem* is not a name ``entry_file_stem`` produces.
    """
    prefix, _, value = stem.partition("-")
    field = f"{prefix}_id"
    if field == "imdb_id" and IMDB_ID_PATTERN.fullmatch(value):
        return field, value
    if field in {"tmdb_id", "tvdb_id"} and value.isascii() and value.isdigit():
        number = int(value)
        if 0 < number <= MAX_EXTERNAL_ID and str(number) == value:
            return field, number
    raise ValueError(f"Not an entry name: {stem}")


def entry_repo_path(entry: Identified) -> str:
    """Return the repository path of an entry's file: ``data/movies/tmdb-603.json``.

    Raises:
        ValueError: When the entry has no identifier to name it after.
    """
    return f"data/{ENTRY_FOLDERS[entry['media_type']]}/{entry_file_stem(entry)}.json"


def entry_identities(entry: Identified) -> list[Identity]:
    """Return the ``(media type, field, value)`` keys that identify an entry.

    No two entries of a catalog may share one.
    """
    return [
        (entry["media_type"], field, value)
        for field in IDENTITY_FIELDS
        if (value := entry.get(field)) is not None
    ]


def season_posters(entry: Entry) -> dict[int, str]:
    """Return an entry's season posters, by season number."""
    return {
        season["season_num"]: season["poster_url"]
        for season in entry.get("seasons", [])
    }


def replaced_fields(held: Entry, given: Entry) -> list[str]:
    """Name the fields where *given* puts another value in place of one *held* has.

    A season is named ``seasons.<number>``. A field *given* leaves empty
    replaces nothing, and neither does the theme ThemerrDB already gives.
    Saying that a title has no theme replaces the one held.
    """

    def replaces(name: str) -> bool:
        old, new = held.get(name), given.get(name)
        if name == "youtube_id_overturedb":
            if given.get("no_theme"):
                return old is not None
            if new == held["youtube_id_themerrdb"]:
                return False
        return old is not None and new is not None and old != new

    posters = season_posters(held)
    return [
        *(
            name
            for name in entry_fields(held["media_type"])
            if name != "seasons" and replaces(name)
        ),
        *(
            f"seasons.{number}"
            for number, url in season_posters(given).items()
            if posters.get(number, url) != url
        ),
    ]


def entry_art_urls(entry: Entry) -> list[tuple[str, str]]:
    """Return each artwork link of an entry with the path it sits at."""
    fields = [
        *((field, entry.get(field)) for field in ART_FIELDS),
        *(
            (f"seasons.{index}.poster_url", season["poster_url"])
            for index, season in enumerate(entry.get("seasons", []))
        ),
    ]
    # ty: ignore[invalid-explicit-return] -- it widens .get() over mixed keys to any value
    return [(path, url) for path, url in fields if url is not None]


def is_object(value: object) -> TypeIs[dict[str, Any]]:
    """Whether a parsed JSON value is an object."""
    return isinstance(value, dict)


def is_array(value: object) -> TypeIs[list[Any]]:
    """Whether a parsed JSON value is an array."""
    return isinstance(value, list)


# JSON scalar types are preserved: IDs and years are never coerced from strings,
# floats, or booleans before they become database keys.
def _integer(_checker: TypeChecker, value: object) -> bool:
    return type(value) is int


_TYPES: TypeChecker = Draft202012Validator.TYPE_CHECKER
_Validator = validators.create(  # pyright: ignore[reportUnknownMemberType] -- jsonschema's stubs leave its version parameter untyped
    meta_schema=Draft202012Validator.META_SCHEMA,
    validators=Draft202012Validator.VALIDATORS,
    type_checker=_TYPES.redefine("integer", _integer),
)
_ENTRY_VALIDATOR: Validator = _Validator(ENTRY_SCHEMA)
_CATALOG_VALIDATOR: Validator = _Validator(CATALOG_SCHEMA)


def _validated(value: object, validator: Validator, contract: str) -> Any:  # ruff: ignore[any-type] -- the schema says what it holds, so the caller names the type
    """Return *value* once *validator* accepts it, for the caller to name its type.

    The schema it was checked against is what says what it holds.
    """
    if not is_object(value):
        raise ValueError(f"{contract} contract violation at root: not an object")
    try:
        validator.validate(value)
    except ValidationError as exc:
        path = ".".join(str(part) for part in exc.absolute_path) or "root"
        raise ValueError(
            f"{contract} contract violation at {path}: {exc.message}"
        ) from exc
    return value


def validate_entry(value: object) -> Entry:
    """Return *value* once it is a valid catalog entry.

    Raises:
        ValueError: The entry breaks the contract.
    """
    entry: Entry = _validated(value, _ENTRY_VALIDATOR, "Catalog")
    _seasons(entry)
    _youtube_ids(entry)
    _art_urls(entry)
    return entry


def _art_urls(entry: Entry) -> None:
    for path, url in entry_art_urls(entry):
        try:
            check_catalog_art_url(url)
        except ValueError as exc:
            raise ValueError(f"Catalog contract violation at {path}: {exc}") from exc
    for field in CONSISTENT_POSTER_FIELDS:
        consistent = entry.get(field)
        if consistent is not None and (
            problem := consistent_poster_problem(consistent)
        ):
            raise ValueError(f"Catalog contract violation at {field}: {problem}")


def _youtube_ids(entry: Entry) -> None:
    yt_overturedb = entry.get("youtube_id_overturedb")
    yt_themerrdb = entry.get("youtube_id_themerrdb")
    if (
        yt_overturedb is not None
        and yt_themerrdb is not None
        and yt_overturedb == yt_themerrdb
    ):
        raise ValueError(
            "youtube_id_overturedb and youtube_id_themerrdb must be different"
        )


def _seasons(entry: Entry) -> None:
    numbers = [season["season_num"] for season in entry.get("seasons", [])]
    if len(set(numbers)) != len(numbers):
        raise ValueError("Catalog entry contains duplicate season numbers")


def validate_entries(values: list[object]) -> list[Entry]:
    """Return *values* once each is a valid entry and no two name the same title.

    Raises:
        ValueError: An entry breaks the contract, or two name the same title.
    """
    entries = [validate_entry(value) for value in values]
    _identities(entries)
    return entries


def _identities(entries: list[Entry]) -> None:
    identities: set[Identity] = set()
    for entry in entries:
        for key in entry_identities(entry):
            if key in identities:
                raise ValueError(f"Duplicate catalog identity: {key}")
            identities.add(key)


def validate_header(value: object) -> CatalogHeader:
    """Return *value* once it is a valid catalog header of this schema version.

    Raises:
        ValueError: The header breaks the contract or has another schema version.
    """
    # Check the version first so unsupported catalogs have a clear error.
    if not is_object(value):
        raise ValueError("Payload is not a OvertureDB catalog")
    if value.get("schema_version") != SCHEMA_VERSION:
        raise ValueError("Unsupported catalog schema_version")
    header: CatalogHeader = _validated(value, _CATALOG_VALIDATOR, "Catalog")
    datetime.fromisoformat(header["generated_at"])
    return header


def dump_catalog(header: CatalogHeader, entries: Iterable[Entry]) -> bytes:
    """Serialize JSON Lines: the header record, then one entry per line."""
    return b"".join(
        json.dumps(
            record, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ).encode()
        + b"\n"
        for record in (header, *entries)
    )


def read_catalog(data: bytes) -> list[Entry]:
    """Return the entries of a published catalog.

    Raises:
        ValueError: The header or an entry breaks the contract, or two entries
            name the same title.
    """
    lines = data.splitlines() or [b""]
    header, *records = [_record(line) for line in lines]
    validate_header(header)
    return validate_entries(records)


def _record(line: bytes) -> object:
    return json.loads(line, object_pairs_hook=_unique_keys)


def _unique_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    record = dict(pairs)
    if len(record) != len(pairs):
        raise ValueError("Catalog record repeats a key")
    return record


# Presets: ready-made collections, sets and groups Overture copies into a
# library. Overture's models define and check them; the contract holds what
# both sides name them by.

#: The version of the preset file format and of the published presets bundle.
#: It increases only when Overture could not read a preset as it stands.
PRESET_VERSION = 2
#: A preset's ID, which names its file and the folder of its images.
PRESET_ID_PATTERN = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
#: The repository folder preset files and their image folders live in.
PRESET_DIR = "data/presets"
#: The issue form that contributes a preset.
PRESET_ISSUE_FORM = "preset.yml"
#: The issue form field each part of a preset contribution fills.
PRESET_ISSUE_FORM_FIELDS: frozendict[str, str] = frozendict(
    {
        "id": "preset_id",
        "title": "preset_title",
        "description": "preset_description",
        "category": "category",
        "tags": "tags",
        "file": "preset_file",
        "images": "images",
        "licence": "licence",
        "reason": "modification_reason",
        "remove": "remove",
    }
)


def dump_presets(header: BundleHeader, presets: Iterable[dict[str, Any]]) -> bytes:
    """Serialize the published presets bundle: the header with every preset."""
    return json.dumps(
        {**header, "presets": list(presets)},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode()


def read_presets(data: bytes) -> tuple[BundleHeader, list[object]]:
    """Return a presets bundle's header and its presets, each still unchecked.

    The bundle has no version of its own: each preset names its
    ``preset_version`` and is validated on its own, so one an older reader
    cannot use leaves the others usable.

    Raises:
        ValueError: When the bundle is not one this contract reads.
    """
    bundle = _record(data)
    if not is_object(bundle):
        raise ValueError("Payload is not an OvertureDB presets bundle")
    presets = bundle.get("presets")
    if not is_array(presets):
        raise ValueError("Presets bundle has no presets list")
    generated_at, source_revision = (
        bundle.get("generated_at"),
        bundle.get("source_revision"),
    )
    if not isinstance(generated_at, str) or not isinstance(source_revision, str):
        raise ValueError("Presets bundle header is incomplete")
    datetime.fromisoformat(generated_at)
    unchecked: list[object] = presets
    return {"generated_at": generated_at, "source_revision": source_revision}, unchecked
