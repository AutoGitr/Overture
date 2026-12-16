"""Media server REST schemas."""

lazy from overture.domain import MediaServerState, MediaType, ServerType
lazy from overture.schemas.base import PublicText, StrictBaseModel


class ServerLibraryRead(StrictBaseModel):
    """One movie or show library on a media server."""

    #: Overture's ID of the library, which names its server as well.
    key: str
    title: str
    media_type: MediaType
    #: The database's number of its server.
    server_id: int


class MediaServerRead(StrictBaseModel):
    """One media server MEDIA_SERVERS configures, the lead first."""

    #: The database's number of the server, which library IDs carry.
    id: int
    #: Its name in MEDIA_SERVERS, as shown to users.
    title: str
    type: ServerType
    #: It has collections Overture can manage.
    collections: bool


class ServerWebLinksRead(StrictBaseModel):
    """Where one server's web app opens an item or a collection.

    ``{id}`` in each stands for the item's or collection's server ID.
    """

    #: The database's number of the server.
    server_id: int
    item: str
    collection: str


class MediaServerStatus(StrictBaseModel):
    """Whether one media server answered Overture's last request."""

    #: The database's number of the server.
    server_id: int
    #: Its name in MEDIA_SERVERS, as shown to users.
    title: str
    state: MediaServerState = MediaServerState.UNKNOWN
    #: What the person running Overture can do about it, while it is down.
    message: PublicText = ""
