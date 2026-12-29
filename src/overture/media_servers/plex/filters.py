"""What Plex's filters select, and what its titles say of their values."""

lazy import urllib.parse
lazy from collections import defaultdict
lazy from collections.abc import Callable

lazy from overture.collection_rules.fields import PLEX_COLLECTION_KEY
lazy from overture.domain import MediaType, TermKind
lazy from overture.media_servers.adapters import (
    StreamMetadata,
    audio_layout_label,
    stream_codec_label,
    stream_language_label,
)
lazy from overture.media_servers.plex.connection import PlexConnection
lazy from overture.media_servers.wire import (
    PLEX_ITEMS,
    PlexMetadata,
    wire_object,
)

#: Plex's metadata type number of each media type.
PLEX_TYPES = frozendict({MediaType.MOVIE: 1, MediaType.SHOW: 2})
#: Plex's metadata type number for episodes, whose fields show sections test.
_EPISODE_TYPE = 4
#: What a listing read for its keys leaves out: by default Plex reads each row's
#: media, tags and summary too.
KEYS_ONLY = frozendict(
    {
        "excludeElements": (
            "Media,Genre,Country,Guid,Rating,Collection,Director,Writer,Role,"
            "Producer,Similar,Style,Mood,Format"
        ),
        "excludeFields": "summary,tagline",
    }
)
#: Rows a page of such a listing holds. They are small, and a section is listed
#: once for each value its episodes hold, so most fit one request a value.
_KEYS_PAGE_SIZE = 1000


def _codec_name(title: str, _key: str) -> str | None:
    return stream_codec_label(title)


def _layout_name(title: str, _key: str) -> str | None:
    return audio_layout_label(title)


#: The stream fields, whose values Plex names its own way (``dca``, ``Deutsch``),
#: with the term each fills and how Overture names a value of it.
_STREAM_FIELDS: frozendict[str, tuple[TermKind, Callable[[str, str], str | None]]] = (
    frozendict(
        {
            "audioLanguage": (TermKind.AUDIO_LANGUAGE, stream_language_label),
            "subtitleLanguage": (TermKind.SUBTITLE_LANGUAGE, stream_language_label),
            "videoCodec": (TermKind.VIDEO_CODEC, _codec_name),
            "audioCodec": (TermKind.AUDIO_CODEC, _codec_name),
            "subtitleCodec": (TermKind.SUBTITLE_CODEC, _codec_name),
            "audioLayout": (TermKind.AUDIO_LAYOUT, _layout_name),
        }
    )
)
#: Where an item's metadata lists a filter field's values, when not under the
#: field's capitalised name.
_TAG_LISTS = {"actor": "Role"}


def _value_name(field: str, key: str, title: str) -> str | None:
    """Name a value Plex lists for a filter field as synced items hold it.

    ``None`` is a stream value items never hold, such as an unknown language.
    """
    stream = _STREAM_FIELDS.get(field.removeprefix("episode."))
    return stream[1](title, key) if stream else title


def _filter_key(key: str) -> str:
    """Decode a filter value's key; Plex percent-encodes some once or twice.

    Studios arrive as ``A%2520B`` and ratings as ``16%2B``, and Plex matches
    only the decoded value.
    """
    while (decoded := urllib.parse.unquote(key)) != key:
        key = decoded
    return key


async def matching_keys(
    api: PlexConnection, section_key: str, item_type: int, **filters: str | int
) -> list[PlexMetadata]:
    """The section's items of a type that pass *filters*, read for their keys."""
    return await api.pages(
        f"/library/sections/{section_key}/all",
        PLEX_ITEMS,
        identity="ratingKey",
        params={"type": item_type, **filters, **KEYS_ONLY},
        page_size=_KEYS_PAGE_SIZE,
    )


async def in_progress_shows(api: PlexConnection, section_key: str) -> set[str]:
    """Return the shows of a section with an episode partly played."""
    return {
        str(key)
        for row in await matching_keys(api, section_key, _EPISODE_TYPE, inProgress=1)
        if (key := row.get("grandparentRatingKey")) is not None
    }


async def show_streams(
    api: PlexConnection, section_key: str
) -> dict[str, StreamMetadata]:
    """Return what the episodes of each show in a section are, by show.

    A show section filters its shows by their episodes' streams, so one
    listing per value its episodes hold covers every show.
    """
    held: dict[str, StreamMetadata] = defaultdict(StreamMetadata)

    async def shows(name: str, key: str) -> list[StreamMetadata]:
        rows = await matching_keys(
            api, section_key, PLEX_TYPES[MediaType.SHOW], **{f"episode.{name}": key}
        )
        return [held[str(row["ratingKey"])] for row in rows]

    async def choices(name: str) -> list[tuple[str, str]]:
        return await filter_choices(api, section_key, MediaType.SHOW, f"episode.{name}")

    for resolution, _ in await choices("resolution"):
        for streams in await shows("resolution", resolution):
            streams.add(TermKind.RESOLUTION, resolution)
    for name, (kind, _) in _STREAM_FIELDS.items():
        for key, value in await choices(name):
            for streams in await shows(name, key):
                streams.add(kind, value)
    for streams in await shows("hdr", "1"):
        streams.hdr = True
    for streams in await shows("dovi", "1"):
        streams.dolby_vision = streams.hdr = True
    for streams in await shows("hdr10plus", "1"):
        streams.hdr10_plus = streams.hdr = True
    for streams in await shows("atmos", "1"):
        streams.atmos = True
    return held


async def collections_of(api: PlexConnection, section_key: str) -> list[PlexMetadata]:
    """Return a section's collections with their theme field."""
    return await api.items(
        f"/library/sections/{section_key}/collections",
        {"includeGuids": 0, "includeFields": "theme"},
    )


async def filter_choices(
    api: PlexConnection, section_key: str, media_type: MediaType, field: str
) -> list[tuple[str, str]]:
    """List the keys and names of a field's values in a section.

    Show sections list the values of an ``episode.`` field among episodes.
    Plex filters by a collection's index and keeps each under the title it
    was made with, so collections are given by their rating key, which
    names them for good. Plex cannot filter by a smart collection.

    A stream field's values are named as synced items hold them, so one
    name can stand for several keys (``5.1`` and ``5.1(side)``).
    """
    if field == PLEX_COLLECTION_KEY:
        return [
            (str(row["index"]), str(row["ratingKey"]))
            for row in await collections_of(api, section_key)
            if "index" in row and not is_smart(row)
        ]
    episode_field = field.removeprefix("episode.")
    container = await api.get(
        f"/library/sections/{section_key}/{episode_field}",
        params={
            "type": _EPISODE_TYPE if episode_field != field else PLEX_TYPES[media_type]
        },
    )
    entries: list[object] = container.get("Directory") or []
    return [
        (key, name)
        for entry in map(wire_object, entries)
        if entry.get("key") is not None
        and (key := _filter_key(str(entry["key"])))
        and (name := _value_name(field, key, str(entry.get("title") or key)))
    ]


def is_smart(collection: PlexMetadata) -> bool:
    """Whether Plex keeps the collection by a filter."""
    return str(collection.get("smart")) in {"1", "true", "True"}


async def item_filter_choices(
    api: PlexConnection, rating_key: str, field: str
) -> list[tuple[str, str]]:
    """List the keys and names of the values an item holds in a filter field.

    A section's list of a field's values can leave out many that its items
    hold, such as most actors, while each item names its own with the
    filter that selects them (``actor=95049``).
    """
    item = await api.metadata(rating_key) or {}
    entries: list[object] = item.get(_TAG_LISTS.get(field, field.capitalize())) or []
    return [
        (key, str(entry.get("tag") or key))
        for entry in map(wire_object, entries)
        if (key := _filter_key(str(entry.get("filter", "")).partition("=")[2]))
    ]
