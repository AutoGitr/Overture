"""The metadata collection criteria test, and where each server can test it.

Overture evaluates criteria against the metadata item sync stores, so a field
works for regular collections only where the server supplies that metadata.
Plex smart collections are evaluated by Plex, which tests its own fields.
"""

lazy from dataclasses import dataclass
lazy from typing import Literal, get_args

lazy from overture.domain import (
    DEFAULT_COLLECTION_ORDER,
    Agreement,
    ArtSource,
    AssetStatus,
    CollectionOrder,
    FieldKind,
    FilterField,
    FilterOperator,
    MediaType,
    MetadataIssue,
    ServerType,
    SetDimension,
    ThemeIdSource,
)

type PlexFieldType = Literal["string", "tag", "integer", "float", "date", "boolean"]

_ALL_MEDIA = frozenset(MediaType)
_MOVIES = frozenset({MediaType.MOVIE})
_SHOWS = frozenset({MediaType.SHOW})
_EVERY_SERVER = frozenset(ServerType)
_PLEX = frozenset({ServerType.PLEX})
_NO_SERVER: frozenset[ServerType] = frozenset()


@dataclass(slots=True, frozen=True)
class PlexField:
    """How Plex's media query language names and types a field.

    ``tag`` fields take the keys Plex lists for the section's values, such as
    tag IDs or language codes, rather than their names. ``scale`` converts
    Overture's unit into Plex's (minutes into milliseconds). ``show_key``
    names the field in show sections where Plex tests it under another name,
    which lets smart collections of shows test it even where Overture cannot.
    """

    key: str
    type: PlexFieldType
    scale: int = 1
    show_key: str | None = None
    #: The sections whose ``!=`` Plex honours: it lists only ``=`` for some
    #: fields, and tests some show fields' ``!=`` on any one episode.
    negatable: frozenset[MediaType] = _ALL_MEDIA
    #: Plex sorts by some fields its media queries cannot filter on.
    filterable: bool = True
    #: Sync stores the key Plex lists (``4k``), not its name (``4K``).
    keyed: bool = False

    def value_of(self, key: str, title: str) -> str:
        """The value criteria hold for a value Plex lists as *key* and *title*."""
        return key if self.keyed else title

    def key_for(self, media_type: MediaType) -> str:
        """The field's name in a section of *media_type*."""
        return (
            self.show_key
            if media_type is MediaType.SHOW and self.show_key
            else self.key
        )


#: The field Plex tests a title's collections by, which it lists by rating key.
PLEX_COLLECTION_KEY = "collection"


def _media(
    key: str,
    kind: PlexFieldType,
    *,
    scale: int = 1,
    negatable: frozenset[MediaType] = _ALL_MEDIA,
    keyed: bool = False,
) -> PlexField:
    """A field of the media files, which show sections test on their episodes."""
    return PlexField(
        key,
        kind,
        scale=scale,
        show_key=f"episode.{key}",
        negatable=negatable,
        keyed=keyed,
    )


#: A value a field can hold and how it is named to people.
type Choice = tuple[str, str]

_STATUSES: tuple[Choice, ...] = tuple(
    (status.value, status.value.capitalize()) for status in AssetStatus
)
_AGREEMENTS: tuple[Choice, ...] = tuple(
    (agreement, agreement.capitalize()) for agreement in get_args(Agreement.__value__)
)
_ART_SOURCES: tuple[Choice, ...] = tuple(
    (source.value, source.label)
    for source in ArtSource
    if source is not ArtSource.OVERTUREDB
)
_THEME_SOURCES: tuple[Choice, ...] = tuple(
    (source.value, source.label) for source in ThemeIdSource
)
_METADATA_ISSUES: tuple[Choice, ...] = tuple(
    (issue.value, issue.label) for issue in MetadataIssue
)
#: The statuses TMDB gives shows.
_SHOW_STATUSES: tuple[Choice, ...] = tuple(
    (status, status)
    for status in (
        "Returning Series",
        "In Production",
        "Planned",
        "Pilot",
        "Ended",
        "Canceled",
    )
)


@dataclass(slots=True, frozen=True)
class FieldSpec:
    """One criteria field: its value kind, media types and evaluators."""

    label: str
    kind: FieldKind
    plex: PlexField | None = None
    media_types: frozenset[MediaType] = _ALL_MEDIA
    #: Servers whose synced metadata lets Overture evaluate the field.
    local: frozenset[ServerType] = _EVERY_SERVER
    #: TMDB enrichment stores the value, which needs ``TMDB_READ_ACCESS_TOKEN``.
    tmdb: bool = False
    #: The library's own status of a title, which library filters test and
    #: collections never do.
    library_only: bool = False
    #: The values the field can hold, when they are a fixed set.
    choices: tuple[Choice, ...] = ()
    #: Any value can be named, beyond those the library holds: an ID, a TMDB
    #: keyword no title has yet, or a label to give titles later.
    free: bool = False
    #: Its values are IDs, which criteria keep while what they name is renamed.
    by_id: bool = False
    #: Its values name something on this install alone, such as a folder path.
    local_values: bool = False

    @property
    def portable(self) -> bool:
        """Whether criteria testing it mean the same on another install."""
        return not (self.by_id or self.library_only or self.local_values)


def _status(
    label: str,
    kind: FieldKind = FieldKind.TAG,
    *,
    media_types: frozenset[MediaType] = _ALL_MEDIA,
    choices: tuple[Choice, ...] = (),
) -> FieldSpec:
    """The library's own status of a title."""
    return FieldSpec(
        label,
        kind,
        media_types=media_types,
        local=_NO_SERVER,
        library_only=True,
        choices=choices,
    )


FIELDS: frozendict[FilterField, FieldSpec] = frozendict(
    {
        FilterField.TITLE: FieldSpec(
            "Title", FieldKind.TEXT, PlexField("title", "string")
        ),
        FilterField.TMDB_ID: FieldSpec("TMDB ID", FieldKind.TAG, free=True),
        FilterField.TVDB_ID: FieldSpec("TVDB ID", FieldKind.TAG, free=True),
        FilterField.IMDB_ID: FieldSpec("IMDb ID", FieldKind.TAG, free=True),
        FilterField.STUDIO: FieldSpec(
            "Studio", FieldKind.TEXT, PlexField("studio", "string")
        ),
        FilterField.EDITION: FieldSpec(
            "Edition",
            FieldKind.TEXT,
            PlexField("editionTitle", "string"),
            media_types=_MOVIES,
            local=_PLEX,
        ),
        FilterField.GENRE: FieldSpec("Genre", FieldKind.TAG, PlexField("genre", "tag")),
        FilterField.ACTOR: FieldSpec("Actor", FieldKind.TAG, PlexField("actor", "tag")),
        FilterField.DIRECTOR: FieldSpec(
            "Director", FieldKind.TAG, PlexField("director", "tag"), media_types=_MOVIES
        ),
        FilterField.WRITER: FieldSpec(
            "Writer", FieldKind.TAG, PlexField("writer", "tag"), media_types=_MOVIES
        ),
        FilterField.PRODUCER: FieldSpec(
            "Producer", FieldKind.TAG, PlexField("producer", "tag"), media_types=_MOVIES
        ),
        FilterField.COUNTRY: FieldSpec(
            "Country", FieldKind.TAG, PlexField("country", "tag")
        ),
        FilterField.LABEL: FieldSpec(
            "Label", FieldKind.TAG, PlexField("label", "tag"), free=True
        ),
        FilterField.COLLECTION: FieldSpec(
            "Collection",
            FieldKind.TAG,
            PlexField(PLEX_COLLECTION_KEY, "tag"),
            by_id=True,
        ),
        # Overture knows every collection's members, so Plex tests it by label.
        FilterField.IN_COLLECTION: FieldSpec("In a collection", FieldKind.BOOLEAN),
        FilterField.CONTENT_RATING: FieldSpec(
            "Content rating", FieldKind.TAG, PlexField("contentRating", "tag")
        ),
        FilterField.NETWORK: FieldSpec(
            "Network",
            FieldKind.TAG,
            PlexField("network", "tag"),
            media_types=_SHOWS,
            tmdb=True,
        ),
        FilterField.RESOLUTION: FieldSpec(
            "Resolution",
            FieldKind.TAG,
            _media("resolution", "tag", negatable=frozenset(), keyed=True),
        ),
        FilterField.AUDIO_LANGUAGE: FieldSpec(
            "Audio language", FieldKind.TAG, _media("audioLanguage", "tag")
        ),
        FilterField.SUBTITLE_LANGUAGE: FieldSpec(
            "Subtitle language", FieldKind.TAG, _media("subtitleLanguage", "tag")
        ),
        FilterField.VIDEO_CODEC: FieldSpec(
            "Video codec", FieldKind.TAG, _media("videoCodec", "tag")
        ),
        FilterField.AUDIO_CODEC: FieldSpec(
            "Audio codec", FieldKind.TAG, _media("audioCodec", "tag")
        ),
        FilterField.SUBTITLE_CODEC: FieldSpec(
            "Subtitle codec", FieldKind.TAG, _media("subtitleCodec", "tag")
        ),
        # Plex filters sizes in bytes and bitrates in bits per second.
        FilterField.FILE_SIZE: FieldSpec(
            "File size (GB)",
            FieldKind.NUMBER,
            _media("mediaSize", "integer", scale=1_000_000_000),
            media_types=_MOVIES,
        ),
        FilterField.BITRATE: FieldSpec(
            "Bitrate (Mbps)",
            FieldKind.NUMBER,
            _media("mediaBitrate", "integer", scale=1_000_000),
            media_types=_MOVIES,
        ),
        FilterField.AUDIO_LAYOUT: FieldSpec(
            "Audio channels", FieldKind.TAG, _media("audioLayout", "tag")
        ),
        FilterField.HDR: FieldSpec(
            "HDR", FieldKind.BOOLEAN, _media("hdr", "boolean", negatable=_MOVIES)
        ),
        FilterField.DOLBY_VISION: FieldSpec(
            "Dolby Vision", FieldKind.BOOLEAN, _media("dovi", "boolean")
        ),
        FilterField.HDR10_PLUS: FieldSpec(
            "HDR10+", FieldKind.BOOLEAN, _media("hdr10plus", "boolean")
        ),
        FilterField.ATMOS: FieldSpec(
            "Dolby Atmos", FieldKind.BOOLEAN, _media("atmos", "boolean")
        ),
        FilterField.YEAR: FieldSpec(
            "Year", FieldKind.NUMBER, PlexField("year", "integer")
        ),
        FilterField.DECADE: FieldSpec(
            "Decade", FieldKind.NUMBER, PlexField("decade", "integer")
        ),
        FilterField.CRITIC_RATING: FieldSpec(
            "Critic rating",
            FieldKind.NUMBER,
            PlexField("rating", "float", filterable=False),
        ),
        FilterField.AUDIENCE_RATING: FieldSpec(
            "Audience rating",
            FieldKind.NUMBER,
            PlexField("audienceRating", "float", filterable=False),
        ),
        FilterField.USER_RATING: FieldSpec(
            "User rating",
            FieldKind.NUMBER,
            PlexField("userRating", "float"),
            local=_PLEX,
        ),
        FilterField.AGE_RATING: FieldSpec(
            "Minimum age",
            FieldKind.NUMBER,
            PlexField("contentRatingAge", "integer"),
            local=_NO_SERVER,
        ),
        FilterField.DURATION: FieldSpec(
            "Duration (minutes)",
            FieldKind.NUMBER,
            PlexField("duration", "integer", scale=60_000),
            media_types=_MOVIES,
        ),
        FilterField.PLAYS: FieldSpec(
            "Plays",
            FieldKind.NUMBER,
            PlexField("viewCount", "integer"),
            media_types=_MOVIES,
            local=_PLEX,
        ),
        FilterField.ADDED: FieldSpec(
            "Date added", FieldKind.DATE, PlexField("addedAt", "date")
        ),
        FilterField.RELEASED: FieldSpec(
            "Release date", FieldKind.DATE, PlexField("originallyAvailableAt", "date")
        ),
        FilterField.LAST_PLAYED: FieldSpec(
            "Last played",
            FieldKind.DATE,
            PlexField("lastViewedAt", "date"),
            local=_PLEX,
        ),
        FilterField.EPISODE_ADDED: FieldSpec(
            "Episode added",
            FieldKind.DATE,
            PlexField("episode.addedAt", "date"),
            media_types=_SHOWS,
            local=_NO_SERVER,
        ),
        FilterField.EPISODE_LAST_PLAYED: FieldSpec(
            "Episode last played",
            FieldKind.DATE,
            PlexField("episode.lastViewedAt", "date"),
            media_types=_SHOWS,
            local=_NO_SERVER,
        ),
        FilterField.UNPLAYED_EPISODES: FieldSpec(
            "Unplayed episodes",
            FieldKind.NUMBER,
            PlexField("unviewedLeafCount", "integer", filterable=False),
            media_types=_SHOWS,
            local=_NO_SERVER,
        ),
        FilterField.UNPLAYED: FieldSpec(
            "Unplayed",
            FieldKind.BOOLEAN,
            PlexField("unwatched", "boolean", show_key="unwatchedLeaves"),
            local=_PLEX,
        ),
        FilterField.IN_PROGRESS: FieldSpec(
            "In progress",
            FieldKind.BOOLEAN,
            _media("inProgress", "boolean", negatable=_MOVIES),
            local=_PLEX,
        ),
        FilterField.VERSIONS: FieldSpec(
            "Versions", FieldKind.NUMBER, media_types=_MOVIES, local=_PLEX
        ),
        FilterField.FOLDER: FieldSpec("Folder", FieldKind.TEXT, local_values=True),
        FilterField.ORIGINAL_LANGUAGE: FieldSpec(
            "Original language", FieldKind.TAG, tmdb=True
        ),
        FilterField.ORIGIN_COUNTRY: FieldSpec(
            "Origin country", FieldKind.TAG, tmdb=True
        ),
        FilterField.TMDB_RATING: FieldSpec("TMDB rating", FieldKind.NUMBER, tmdb=True),
        FilterField.TMDB_VOTES: FieldSpec("TMDB votes", FieldKind.NUMBER, tmdb=True),
        FilterField.TMDB_KEYWORD: FieldSpec(
            "TMDB keyword", FieldKind.TAG, tmdb=True, free=True
        ),
        FilterField.COMPANY: FieldSpec("Production company", FieldKind.TAG, tmdb=True),
        FilterField.STREAMING: FieldSpec("Streaming on", FieldKind.TAG, tmdb=True),
        FilterField.SHOW_STATUS: FieldSpec(
            "Show status",
            FieldKind.TAG,
            media_types=_SHOWS,
            tmdb=True,
            choices=_SHOW_STATUSES,
        ),
        FilterField.LAST_AIRED: FieldSpec(
            "Last aired", FieldKind.DATE, media_types=_SHOWS, tmdb=True
        ),
        FilterField.MONITORED: _status("Monitored", FieldKind.BOOLEAN),
        FilterField.ART_STATUS: _status("Art status", choices=_STATUSES),
        FilterField.POSTER_STATUS: _status("Poster status", choices=_STATUSES),
        FilterField.BACKGROUND_STATUS: _status("Background status", choices=_STATUSES),
        FilterField.SEASON_POSTERS_STATUS: _status(
            "Season posters status", choices=_STATUSES, media_types=_SHOWS
        ),
        FilterField.POSTER_SOURCE: _status("Poster source", choices=_ART_SOURCES),
        FilterField.BACKGROUND_SOURCE: _status(
            "Background source", choices=_ART_SOURCES
        ),
        FilterField.SEASON_POSTERS_SOURCE: _status(
            "Season posters source", choices=_ART_SOURCES, media_types=_SHOWS
        ),
        FilterField.POSTER_WIDTH: _status("Poster width", FieldKind.NUMBER),
        FilterField.BACKGROUND_WIDTH: _status("Background width", FieldKind.NUMBER),
        # The narrowest bounds them all: any narrower, or every one at least as wide.
        FilterField.SEASON_POSTERS_WIDTH: _status(
            "Season posters width", FieldKind.NUMBER, media_types=_SHOWS
        ),
        FilterField.INCORRECT_ASPECT_RATIO: _status(
            "Incorrect aspect ratio", FieldKind.BOOLEAN
        ),
        FilterField.THEME_STATUS: _status("Theme status", choices=_STATUSES),
        FilterField.THEME_SOURCE: _status("Theme source", choices=_THEME_SOURCES),
        FilterField.THEME_LENGTH: _status("Theme length (seconds)", FieldKind.NUMBER),
        FilterField.METADATA_ISSUE: _status("Metadata issue", choices=_METADATA_ISSUES),
        FilterField.OVERTUREDB_COMPLETE: _status(
            "OvertureDB complete", FieldKind.BOOLEAN
        ),
        FilterField.THEMERRDB_THEME: _status(
            "ThemerrDB has a theme", FieldKind.BOOLEAN
        ),
        FilterField.OVERTUREDB_POSTER: _status(
            "OvertureDB poster", choices=_AGREEMENTS
        ),
        FilterField.OVERTUREDB_BACKGROUND: _status(
            "OvertureDB background", choices=_AGREEMENTS
        ),
        FilterField.OVERTUREDB_SEASON_POSTERS: _status(
            "OvertureDB season posters", choices=_AGREEMENTS, media_types=_SHOWS
        ),
        FilterField.OVERTUREDB_THEME: _status("OvertureDB theme", choices=_AGREEMENTS),
    }
)

OPERATORS: frozendict[FieldKind, tuple[FilterOperator, ...]] = frozendict(
    {
        FieldKind.TEXT: (
            FilterOperator.IS,
            FilterOperator.IS_NOT,
            FilterOperator.CONTAINS,
            FilterOperator.DOES_NOT_CONTAIN,
            FilterOperator.STARTS_WITH,
            FilterOperator.ENDS_WITH,
        ),
        FieldKind.TAG: (FilterOperator.IS, FilterOperator.IS_NOT),
        FieldKind.NUMBER: (
            FilterOperator.IS,
            FilterOperator.IS_NOT,
            FilterOperator.GT,
            FilterOperator.GTE,
            FilterOperator.LT,
            FilterOperator.LTE,
        ),
        FieldKind.DATE: (
            FilterOperator.IN_LAST,
            FilterOperator.NOT_IN_LAST,
            FilterOperator.BEFORE,
            FilterOperator.AFTER,
        ),
        FieldKind.BOOLEAN: (FilterOperator.IS, FilterOperator.IS_NOT),
    }
)


def field_operators(
    field: FilterField, *, smart: MediaType | None
) -> tuple[FilterOperator, ...]:
    """The operators *field* takes, in a Plex smart collection of type *smart*."""
    spec = FIELDS[field]
    operators = OPERATORS[spec.kind]
    if smart and spec.plex is not None and smart not in spec.plex.negatable:
        return tuple(op for op in operators if op is not FilterOperator.IS_NOT)
    return operators


def field_label(field: FilterField, server: ServerType) -> str:
    """Name a field as the media server does: only Plex's labels are not tags."""
    if field is FilterField.LABEL and server is not ServerType.PLEX:
        return "Tag"
    return FIELDS[field].label


def plex_tests(field: FilterField, media_type: MediaType) -> bool:
    """Whether Plex smart collections test the field themselves.

    Overture reads a TMDB fact from TMDB, and offers TMDB's values for it, so
    a smart collection tests it through a label too, even where Plex holds a
    field of the same name: Plex's own values differ (``BBC`` for TMDB's
    ``BBC One``), and the two kinds would select different titles.
    """
    spec = FIELDS[field]
    plex = spec.plex
    return (
        not spec.tmdb
        and plex is not None
        and plex.filterable
        and (
            media_type in spec.media_types
            or (media_type is MediaType.SHOW and plex.show_key is not None)
        )
    )


def field_available(
    field: FilterField, server: ServerType, media_type: MediaType, *, smart: bool
) -> bool:
    """Whether a collection evaluated by Overture, or by Plex if smart, can test it.

    A smart collection tests a field Plex lacks through a label Overture keeps
    on the items matching the condition, refreshed on each sync.
    """
    spec = FIELDS[field]
    local = media_type in spec.media_types and server in spec.local
    if smart:
        return server is ServerType.PLEX and (local or plex_tests(field, media_type))
    return local


def library_field_available(
    field: FilterField, server: ServerType, media_type: MediaType
) -> bool:
    """Whether a library filter can test the field: a status, or synced metadata."""
    spec = FIELDS[field]
    if spec.library_only:
        return media_type in spec.media_types
    return field_available(field, server, media_type, smart=False)


@dataclass(slots=True, frozen=True)
class DimensionSpec:
    """What a collection set enumerates, and how it titles each collection."""

    label: str
    title_format: str = "{value}"
    #: What a new set starts with: the text each value's name drops, and the
    #: order its collections default to.
    strip_prefix: str = ""
    strip_suffix: str = ""
    order_type: CollectionOrder | None = None


DIMENSIONS: frozendict[SetDimension, DimensionSpec] = frozendict(
    {
        SetDimension.DECADE: DimensionSpec("Decades", "{value}s"),
        SetDimension.YEAR: DimensionSpec("Years"),
        SetDimension.GENRE: DimensionSpec("Genres"),
        SetDimension.STUDIO: DimensionSpec("Studios"),
        SetDimension.COUNTRY: DimensionSpec("Countries"),
        SetDimension.CONTENT_RATING: DimensionSpec("Content ratings"),
        SetDimension.RESOLUTION: DimensionSpec("Resolutions"),
        SetDimension.LABEL: DimensionSpec("Labels"),
        SetDimension.ACTOR: DimensionSpec("Actors"),
        SetDimension.DIRECTOR: DimensionSpec("Directors"),
        SetDimension.WRITER: DimensionSpec("Writers"),
        SetDimension.PRODUCER: DimensionSpec("Producers"),
        SetDimension.FRANCHISE: DimensionSpec(
            "TMDB franchises",
            strip_prefix="The ",
            strip_suffix=" Collection",
            order_type=CollectionOrder.RELEASE_ASC,
        ),
        SetDimension.EDITION: DimensionSpec("Editions"),
        SetDimension.NETWORK: DimensionSpec("Networks"),
        SetDimension.ORIGINAL_LANGUAGE: DimensionSpec("Original languages"),
        SetDimension.ORIGIN_COUNTRY: DimensionSpec("Origin countries"),
        SetDimension.STREAMING: DimensionSpec("Streaming services"),
        SetDimension.AUDIO_LANGUAGE: DimensionSpec("Audio languages"),
        SetDimension.SUBTITLE_LANGUAGE: DimensionSpec("Subtitle languages"),
        SetDimension.VIDEO_CODEC: DimensionSpec("Video codecs"),
        SetDimension.AUDIO_CODEC: DimensionSpec("Audio codecs"),
        SetDimension.AUDIO_LAYOUT: DimensionSpec("Audio channels"),
        SetDimension.COMPANY: DimensionSpec("Production companies"),
        SetDimension.TMDB_KEYWORD: DimensionSpec("TMDB keywords"),
        SetDimension.SHOW_STATUS: DimensionSpec("Show statuses"),
        SetDimension.CUSTOM: DimensionSpec("Custom"),
    }
)


def dimension_field(dimension: SetDimension) -> FilterField | None:
    """The field each of the set's collections tests, named as the dimension is.

    Franchises test a TMDB source instead, and custom sets their own conditions.
    """
    if dimension in {SetDimension.FRANCHISE, SetDimension.CUSTOM}:
        return None
    return FilterField(dimension.value)


def dimension_needs_tmdb(dimension: SetDimension) -> bool:
    """Whether the values a set enumerates are facts only TMDB gives."""
    field = dimension_field(dimension)
    return dimension is SetDimension.FRANCHISE or (
        field is not None and FIELDS[field].tmdb
    )


def dimension_available(
    dimension: SetDimension, server: ServerType, media_type: MediaType
) -> bool:
    """Whether a set can enumerate the dimension's values in synced metadata."""
    if dimension is SetDimension.FRANCHISE:
        return media_type is MediaType.MOVIE
    field = dimension_field(dimension)
    return field is None or field_available(field, server, media_type, smart=False)


#: The orders Jellyfin and Emby store on a collection, as their DisplayOrder.
_SERVER_NATIVE_ORDERS = (CollectionOrder.RELEASE_ASC, CollectionOrder.TITLE_ASC)


def order_field(order: CollectionOrder) -> FilterField | None:
    """The field an order sorts by; ``None`` for custom and random orders."""
    if order in {CollectionOrder.CUSTOM, CollectionOrder.RANDOM}:
        return None
    name = order.value.partition(".")[0]
    return FilterField.RELEASED if name == "release" else FilterField(name)


def available_orders(
    server: ServerType, media_type: MediaType, *, smart: bool
) -> list[CollectionOrder]:
    """Orders a collection can use on the server.

    Plex keeps any order Overture computes as a custom order and sorts smart
    collections itself; Jellyfin and Emby offer only their display orders.
    """
    if server is not ServerType.PLEX:
        return [order for order in CollectionOrder if order in _SERVER_NATIVE_ORDERS]

    def keeps(order: CollectionOrder) -> bool:
        if order is CollectionOrder.CUSTOM:
            return not smart
        field = order_field(order)
        if field is None:
            return True
        if smart:
            return _plex_sorts_by(field, media_type)
        return field_available(field, server, media_type, smart=False)

    return [order for order in CollectionOrder if keeps(order)]


def kept_order(
    order: CollectionOrder, server: ServerType, media_type: MediaType, *, smart: bool
) -> CollectionOrder:
    """The order *server* keeps for a collection in *order*.

    A collection spanning servers may be in an order one of them cannot keep;
    that server keeps it in the default order instead.
    """
    return (
        order
        if order in available_orders(server, media_type, smart=smart)
        else DEFAULT_COLLECTION_ORDER
    )


def _plex_sorts_by(field: FilterField, media_type: MediaType) -> bool:
    """Plex sorts smart collections by fields it may not filter on."""
    spec = FIELDS[field]
    return media_type in spec.media_types and spec.plex is not None
