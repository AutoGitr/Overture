"""Consumed provider fields, validated before library reconciliation.

Unknown fields belong to the provider and are ignored. Optional fields allow
partial metadata responses.
"""

lazy from dataclasses import dataclass
lazy from typing import Annotated, Any, Required, TypedDict

lazy from pydantic import Field, TypeAdapter, ValidationError

lazy from overture.media_servers.errors import MediaServerError

type Identifier = Annotated[str, Field(min_length=1)]


@dataclass(slots=True, frozen=True)
class Page[T]:
    """One page of a listing, with the total and offset the server reported."""

    items: list[T]
    total: int | None = None
    offset: int | None = None


def parse_wire[T](adapter: TypeAdapter[T], payload: object) -> T:
    """Return *payload* validated by *adapter*.

    Raises:
        MediaServerError: The payload does not have the shape *adapter* reads.
    """
    try:
        return adapter.validate_python(payload, strict=True)
    except ValidationError as exc:
        raise MediaServerError("Media server returned malformed metadata") from exc


_OBJECT = TypeAdapter(dict[str, Any])


def wire_object(payload: object) -> dict[str, Any]:
    """Return *payload* as a JSON object."""
    return parse_wire(_OBJECT, payload)


class PlexStream(TypedDict, total=False):
    """A Plex media stream: one video, audio or subtitle track."""

    streamType: int | None
    codec: str | None
    colorTrc: str | None
    displayTitle: str | None
    profile: str | None
    language: str | None
    languageCode: str | None
    audioChannelLayout: str | None


class PlexPart(TypedDict, total=False):
    """A Plex media part: one file of a title."""

    file: str
    size: int | None
    Stream: list[PlexStream] | None


class PlexMedia(TypedDict, total=False):
    """A Plex media version of a title, with its files and their format."""

    Part: list[PlexPart] | None
    videoResolution: str | None
    videoCodec: str | None
    audioCodec: str | None
    audioProfile: str | None
    videoProfile: str | None
    bitrate: int | None


class PlexLocation(TypedDict, total=False):
    """A folder a Plex title lives in."""

    path: str


class PlexGuid(TypedDict, total=False):
    """An external ID Plex holds for a title, such as tmdb://603."""

    id: str


class PlexDirector(TypedDict, total=False):
    """A tag Plex lists on a title: a person, genre, country or label."""

    tag: str
    #: The filter selecting the value, such as ``actor=95049``.
    filter: str


class PlexMetadata(TypedDict, total=False):
    """A Plex title, season, episode or collection."""

    ratingKey: Required[Identifier | int]
    grandparentRatingKey: Identifier | int | None
    title: str
    titleSort: str | None
    smart: bool | str | int | None
    content: str | None
    collectionMode: int | str | None
    collectionSort: int | str | None
    collectionFilterBasedOnUser: int | str | None
    year: int | None
    #: An episode's or season's number, and a collection's key in filters.
    index: int
    thumb: str | None
    art: str | None
    theme: str | None
    summary: str | None
    contentRating: str | None
    rating: float | int | None
    audienceRating: float | int | None
    userRating: float | int | None
    editionTitle: str | None
    duration: int | None
    viewCount: int | None
    viewOffset: int | None
    lastViewedAt: int | None
    originallyAvailableAt: str | None
    childCount: int | None
    leafCount: int | None
    viewedLeafCount: int | None
    studio: str | None
    Genre: list[PlexDirector] | None
    Role: list[PlexDirector] | None
    Writer: list[PlexDirector] | None
    Producer: list[PlexDirector] | None
    Country: list[PlexDirector] | None
    Label: list[PlexDirector] | None
    addedAt: int | None
    updatedAt: int | None
    Guid: list[PlexGuid] | None
    Director: list[PlexDirector] | None
    Location: list[PlexLocation] | None
    Media: list[PlexMedia] | None
    Children: PlexChildren | None


class PlexChildren(TypedDict, total=False):
    """The children Plex includes with a title, such as a show's seasons."""

    Metadata: list[PlexMetadata]


class MediaBrowserPerson(TypedDict, total=False):
    """A person Jellyfin or Emby lists on a title."""

    Name: str | None
    Type: str | None


class MediaBrowserNamed(TypedDict, total=False):
    """A named value Jellyfin or Emby lists on a title, such as a studio."""

    Name: str | None


class MediaBrowserStream(TypedDict, total=False):
    """A Jellyfin or Emby media stream: one video, audio or subtitle track."""

    Type: str | None
    Codec: str | None
    Profile: str | None
    Language: str | None
    DisplayLanguage: str | None
    Channels: int | None
    ChannelLayout: str | None
    ColorTransfer: str | None
    VideoRange: str | None
    VideoRangeType: str | None
    DvProfile: int | None
    Hdr10PlusPresentFlag: bool | None
    AudioSpatialFormat: str | None
    ExtendedVideoType: str | None
    DisplayTitle: str | None
    Title: str | None


class MediaBrowserMediaSource(TypedDict, total=False):
    """A Jellyfin or Emby media source: one file of a title."""

    Size: int | None
    Bitrate: int | None
    MediaStreams: list[MediaBrowserStream] | None


class MediaBrowserItem(TypedDict, total=False):
    """A Jellyfin or Emby title, season, episode or collection."""

    Id: Required[Identifier]
    Name: str | None
    SortName: str | None
    Overview: str | None
    Path: str | None
    IsFolder: bool
    ProductionYear: int | None
    ProviderIds: dict[str, str] | None
    ImageTags: dict[str, str] | None
    BackdropImageTags: list[str] | None
    People: list[MediaBrowserPerson] | None
    Studios: list[MediaBrowserNamed] | None
    Genres: list[str] | None
    Tags: list[str] | None
    #: Emby's name for the tags it lists when asked for the Tags field.
    TagItems: list[MediaBrowserNamed] | None
    ProductionLocations: list[str] | None
    OfficialRating: str | None
    CommunityRating: float | int | None
    CriticRating: float | int | None
    Width: int | None
    PremiereDate: str | None
    DateCreated: str | None
    DateLastMediaAdded: str | None
    DateModified: str | None
    Etag: str | None
    SeriesId: str | None
    SeasonId: str | None
    LocationType: str | None
    IndexNumber: int | None
    RunTimeTicks: int | None
    MediaSources: list[MediaBrowserMediaSource] | None


class MediaBrowserImage(TypedDict, total=False):
    """An image Jellyfin or Emby holds for an item."""

    ImageType: Required[str]
    ImageIndex: int | None
    #: Where the server keeps the image file, as the server sees it.
    Path: str | None


class PlexSection(TypedDict, total=False):
    """A Plex library section."""

    key: Required[Identifier | int]
    type: Required[Identifier]
    title: str


class MediaBrowserSection(TypedDict, total=False):
    """A Jellyfin or Emby library."""

    ItemId: Required[Identifier]
    Name: str | None
    CollectionType: str | None


class RemoteImage(TypedDict, total=False):
    """An image a Jellyfin or Emby image provider offers."""

    Url: Required[str]
    ThumbnailUrl: str | None
    Width: int | None
    Height: int | None


class PlexArtwork(TypedDict, total=False):
    """An image Plex offers for a title."""

    key: str
    thumb: str
    width: int | None
    height: int | None


class MediaBrowserPolicy(TypedDict, total=False):
    """The permissions of a Jellyfin or Emby user."""

    IsAdministrator: bool


class MediaBrowserUser(TypedDict, total=False):
    """A Jellyfin or Emby user."""

    Id: Required[Identifier]
    Policy: MediaBrowserPolicy | None


class MediaBrowserIdentity(TypedDict):
    """What Jellyfin or Emby says about itself."""

    Id: Identifier


class PlexIdentity(TypedDict):
    """What a Plex server says about itself."""

    machineIdentifier: Identifier


class PlexAddress(TypedDict, total=False):
    """An address plex.tv offers for reaching a server."""

    uri: str
    address: str
    port: int
    local: bool


class PlexResource(TypedDict, total=False):
    """A server or player signed in to the plex.tv account."""

    provides: str
    clientIdentifier: str
    owned: bool
    connections: list[PlexAddress] | None


PLEX_ITEMS = TypeAdapter(list[PlexMetadata])
PLEX_SECTIONS = TypeAdapter(list[PlexSection])
PLEX_ARTWORK = TypeAdapter(list[PlexArtwork])
MEDIA_BROWSER_ITEMS = TypeAdapter(list[MediaBrowserItem])
MEDIA_BROWSER_SECTIONS = TypeAdapter(list[MediaBrowserSection])
REMOTE_IMAGES = TypeAdapter(list[RemoteImage])
_COUNT: TypeAdapter[int | None] = TypeAdapter(Annotated[int | None, Field(ge=0)])
_MEDIA_BROWSER_IDENTITY = TypeAdapter(MediaBrowserIdentity)
_MEDIA_BROWSER_USERS = TypeAdapter(list[MediaBrowserUser])
_PLEX_IDENTITY = TypeAdapter(PlexIdentity)
_PLEX_RESOURCES = TypeAdapter(list[PlexResource])


def plex_page[T](
    payload: object, rows: TypeAdapter[list[T]], key: str = "Metadata"
) -> Page[T]:
    """Return one page of a Plex listing, which holds its rows by *key*.

    Plex leaves the list out of an empty page, so a missing list is only
    accepted alongside an explicit zero size.
    """
    container = wire_object(payload)
    if key not in container and container.get("size") not in {0, "0"}:
        raise MediaServerError(
            f"Plex returned no {key} listing or explicit empty count"
        )
    return Page(
        parse_wire(rows, container.get(key, [])),
        parse_wire(_COUNT, container.get("totalSize")),
        parse_wire(_COUNT, container.get("offset")),
    )


def plex_items(payload: object) -> list[PlexMetadata]:
    """Return the items of a complete Plex listing."""
    return plex_page(payload, PLEX_ITEMS).items


def plex_machine_identifier(payload: object) -> str:
    """Return the Plex server's machine identifier."""
    return parse_wire(_PLEX_IDENTITY, payload)["machineIdentifier"]


def plex_resources(payload: object) -> list[PlexResource]:
    """Return the servers and players signed in to the plex.tv account."""
    return parse_wire(_PLEX_RESOURCES, payload)


def media_browser_server_id(payload: object) -> str:
    """Return the Jellyfin or Emby server's ID."""
    return parse_wire(_MEDIA_BROWSER_IDENTITY, payload)["Id"]


def media_browser_users(payload: object) -> list[MediaBrowserUser]:
    """Return the Jellyfin or Emby server's users."""
    return parse_wire(_MEDIA_BROWSER_USERS, payload)


def media_browser_page[T](
    payload: object, rows: TypeAdapter[list[T]], key: str = "Items"
) -> Page[T]:
    """Return one page of a Jellyfin or Emby listing, which holds its rows by *key*."""
    listing = wire_object(payload)
    if key not in listing:
        raise MediaServerError(f"Media server returned no {key} listing")
    return Page(
        [] if listing[key] is None else parse_wire(rows, listing[key]),
        parse_wire(_COUNT, listing.get("TotalRecordCount")),
        parse_wire(_COUNT, listing.get("StartIndex")),
    )


def media_browser_items(payload: object) -> list[MediaBrowserItem]:
    """Return the items of a complete Jellyfin or Emby listing.

    Raises:
        MediaServerError: The listing is a page of a longer one.
    """
    page = media_browser_page(payload, MEDIA_BROWSER_ITEMS)
    if page.offset not in {None, 0} or page.total not in {None, len(page.items)}:
        raise MediaServerError("Media server returned an incomplete listing")
    return page.items
