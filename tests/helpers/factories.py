"""Rows, files and catalog entries as tests need them."""

lazy import struct
lazy import zlib
lazy from collections.abc import Mapping
lazy from io import BytesIO
lazy from typing import Any, cast

lazy from PIL import Image
lazy from sqlmodel import SQLModel, inspect

lazy from overture.catalog_contract.contract import Entry, entry_fields
lazy from overture.db.ledger import (
    LOCAL,
    ContentFacts,
    Destination,
    FileFacts,
    confirm_delivery,
    file_facts,
    find_asset,
    local_file,
    read_asset,
    record_content,
    record_file,
    select_art,
    select_theme,
    select_upload,
    selection,
)
lazy from overture.db.models.asset import Asset
lazy from overture.db.models.catalog import StoredEntry
lazy from overture.db.models.media_collection import MediaCollection
lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.models.season import Season
lazy from overture.domain import (
    ArtType,
    CatalogMediaType,
    CollectionPosterStyle,
    ServerAsset,
    ThemeIdSource,
)
lazy from overture.services.storage.content import Content
lazy from overture.utils.art_urls import PublicArtUrl
lazy from overture.utils.hashing import compute_bytes_hash

#: The leading bytes of a JPEG image, a PNG image and an MP3 with an ID3
#: tag: enough for Overture to treat a file as the image or theme it is.
JPEG = b"\xff\xd8\xff\xe0jpeg"
PNG = b"\x89PNG\r\n\x1a\npng"
MP3 = b"ID3\x04mp3"


def theme_audio(
    data: bytes = b"mp3", fingerprint: str | None = None, duration: int | None = None
) -> Content:
    """Return a theme as YouTube's download gives it."""
    facts = ContentFacts(compute_bytes_hash(data), fingerprint, duration=duration)
    return Content(data, facts, ".mp3")


def jpeg(color: str = "blue", size: tuple[int, int] = (4, 6)) -> bytes:
    """Return a JPEG of one colour, in the shape of a poster."""
    buffer = BytesIO()
    Image.new("RGB", size, color).save(buffer, "JPEG")
    return buffer.getvalue()


def png_header(width: int, height: int) -> bytes:
    """Return a PNG that claims *width* by *height* pixels and carries none."""

    def chunk(kind: bytes, data: bytes) -> bytes:
        checksum = struct.pack(">I", zlib.crc32(kind + data))
        return struct.pack(">I", len(data)) + kind + data + checksum

    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(b""))
        + chunk(b"IEND", b"")
    )


def build[Model: SQLModel](model: type[Model], **fields: Any) -> Model:
    """Construct a table row, refusing fields it does not have.

    A table model drops unknown keyword arguments, so a test naming a field
    the model lost would otherwise run with that state silently missing.
    """
    unknown = fields.keys() - inspect(model).attrs.keys()
    if unknown:
        raise TypeError(f"{model.__name__} has no fields {sorted(unknown)}")
    return model(**fields)


#: Artwork slots by kind, each with the fields :func:`seed_asset` takes.
type ArtSpec = dict[str, dict[str, Any]]


def make_season(art: ArtSpec | None = None, **overrides: Any) -> Season:
    """The first season of title 1, its *art* slots filled in."""
    values: dict[str, Any] = {
        "id": 10,
        "media_item_id": 1,
        "season_num": 1,
        "title": "Season 1",
    } | overrides
    season = Season(**values)
    for kind, fields in (art or {}).items():
        seed_asset(season, ArtType(kind), **fields)
    return season


def entry_of(
    media_type: str = "movie", seasons: Mapping[int, str] = frozendict(), **fields: Any
) -> Entry:
    """A catalog entry holding *fields*, with season posters by number."""
    values: dict[str, Any] = dict.fromkeys(entry_fields(media_type))
    values |= {"media_type": media_type, "title": "Title", **fields}
    if media_type == "show":
        values["seasons"] = [
            {"season_num": number, "poster_url": url} for number, url in seasons.items()
        ]
    return cast("Entry", values)


def catalog_entry(media_type: str = "movie", **fields: Any) -> StoredEntry:
    """A stored catalog entry, as :func:`entry_of` builds it."""
    entry = entry_of(str(media_type), **fields)
    return StoredEntry(
        media_type=CatalogMediaType(media_type),
        entry=entry,
        tmdb_id=entry["tmdb_id"],
        tvdb_id=entry.get("tvdb_id"),
        imdb_id=entry.get("imdb_id"),
    )


def seed_asset(
    owner: MediaItem | Season | MediaCollection,
    kind: ArtType | ServerAsset,
    *,
    url: str | None = None,
    upload_hash: str | None = None,
    poster_style: CollectionPosterStyle | None = None,
    file_hash: str | None = None,
    content_hash: str | None = None,
    fingerprint: str | None = None,
    width: int | None = None,
    height: int | None = None,
    file_mtime_ns: int | None = 1,
    file_size: int | None = 1,
) -> Asset:
    """Give *owner* an asset as a test's starting state, through the ledger.

    *url* or *upload_hash* is the selection, unless the asset has one. For a
    title or season,
    *file_hash* is the file found in its folder, which is the selection's
    content unless *content_hash* names other bytes. For a collection,
    *file_hash* is the content Overture uploaded, shown by every copy placed.
    """
    kind = kind.server_asset if isinstance(kind, ArtType) else kind
    if url is not None:
        select_art(owner, kind, PublicArtUrl(url), poster_style=poster_style)
    if upload_hash is not None:
        select_upload(owner, kind, upload_hash)
    selected = selection(read_asset(owner, kind)) is not None
    facts = (
        FileFacts(file_hash, file_mtime_ns, file_size, fingerprint, width, height)
        if file_hash is not None
        else None
    )
    if isinstance(owner, MediaCollection):
        if facts is not None:
            record_content(owner, kind, facts.content())
            asset = find_asset(owner, kind)
            for row in list(asset.deliveries if asset else ()):
                confirm_delivery(
                    owner,
                    kind,
                    Destination(row.server_id, row.server_item_id, row.channel),
                    ref=None,
                )
    else:
        if facts is not None:
            record_file(owner, kind, facts)
        content = content_hash or (file_hash if selected else None)
        if content is not None:
            record_content(
                owner,
                kind,
                facts.content()
                if facts is not None and content == file_hash
                else ContentFacts(content),
            )
    return read_asset(owner, kind)


def theme_of(owner: MediaItem | MediaCollection) -> Asset:
    """Return the owner's theme asset, blank when it has none."""
    return read_asset(owner, ServerAsset.THEME)


def theme_file(owner: MediaItem | MediaCollection) -> FileFacts | None:
    """Return the theme file found for the owner: its folder's, or a server's."""
    return next(
        (
            facts
            for row in theme_of(owner).deliveries
            if (facts := file_facts(row)) is not None
        ),
        None,
    )


def theme_file_hash(owner: MediaItem | MediaCollection) -> str | None:
    """Return the hash of the theme file found for the owner, if any."""
    facts = theme_file(owner)
    return facts.file_hash if facts else None


def server_ref(owner: MediaCollection, kind: ArtType | ServerAsset) -> str | None:
    """Return what the collection's first copy names its current image or theme by."""
    kind = kind.server_asset if isinstance(kind, ArtType) else kind
    return next(
        (
            row.observed_ref
            for row in read_asset(owner, kind).deliveries
            if row.server_id
        ),
        None,
    )


def seed_theme[Owner: (MediaItem, MediaCollection)](
    owner: Owner,
    youtube_id: str | None = None,
    *,
    source: ThemeIdSource = ThemeIdSource.DOWNLOAD,
    title: str | None = None,
    duration: int | None = None,
    file_hash: str | None = None,
    content_hash: str | None = None,
    file_mtime_ns: int | None = 1,
    file_size: int | None = 1,
    file_duration: int | None = None,
    destination: Destination = LOCAL,
    uploaded_as: str | None = None,
) -> Owner:
    """Give *owner* a theme as a test's starting state, through the ledger; return it.

    *file_hash* is the theme file at *destination* (a title's folder unless
    named), which is the selection's content unless *content_hash* names
    other bytes. *uploaded_as* is the server's name for an uploaded theme,
    delivered to *destination*.
    """
    if youtube_id is not None:
        select_theme(owner, youtube_id, source=source, title=title, duration=duration)
    if file_hash is not None:
        record_file(
            owner,
            ServerAsset.THEME,
            FileFacts(file_hash, file_mtime_ns, file_size, duration=file_duration),
            destination=destination,
        )
    content = content_hash or (file_hash if youtube_id is not None else None)
    if uploaded_as is not None:
        content = content or f"youtube:{youtube_id}"
    if content is not None:
        record_content(
            owner,
            ServerAsset.THEME,
            ContentFacts(
                content, duration=file_duration if content == file_hash else None
            ),
        )
    if uploaded_as is not None:
        confirm_delivery(owner, ServerAsset.THEME, destination, ref=uploaded_as)
    return owner


def file_hash_of(asset: Asset) -> str | None:
    """Return the hash of the asset's file in its owner's folder, if any."""
    facts = local_file(asset)
    return facts.file_hash if facts else None


def file_of(asset: Asset) -> FileFacts:
    """Return the facts of the asset's file in its owner's folder."""
    facts = local_file(asset)
    assert facts is not None, "the asset records no local file"
    return facts
