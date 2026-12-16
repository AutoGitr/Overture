"""The response shapes of an asset and its deliveries, in full and in lists."""

lazy from datetime import datetime

lazy from pydantic import Field

lazy from overture.domain import (
    ArtSource,
    ArtStyle,
    AssetStatus,
    CollectionPosterStyle,
    DeliveryChannel,
    ServerAsset,
    ThemeIdSource,
)
lazy from overture.schemas.base import StrictBaseModel


class AssetFileRead(StrictBaseModel):
    """The file in the item's own folder, as the last inspection found it."""

    hash: str
    fingerprint: str | None = None
    width: int | None = None
    height: int | None = None
    #: Seconds of a theme file's audio.
    duration: int | None = None


class AssetDeliveryRead(StrictBaseModel):
    """One place the asset has to be, and whether it holds the content."""

    #: The server whose copy of a collection it is; none for the item's folder.
    server_id: int | None
    channel: DeliveryChannel
    #: The asset is complete only once this place holds its content.
    required: bool
    #: This place holds the content of the current selection.
    delivered: bool
    #: Something is there: a file, or an image or theme the server shows,
    #: whether or not it is the selection.
    present: bool
    #: When it was last checked; none before the first check.
    checked_at: datetime | None


class AssetRead(StrictBaseModel):
    """One artwork slot or theme: its selection, content, deliveries and status."""

    kind: ServerAsset
    status: AssetStatus
    #: ``False`` when nothing is wanted here, which leaves the asset complete.
    needed: bool
    #: It selects something: an artwork link, a kept image or a video.
    selected: bool
    url: str | None = None
    #: A smaller rendition of a selected artwork link, for lists.
    preview_url: str | None = None
    upload_hash: str | None = None
    #: Where selected artwork comes from.
    source: ArtSource | None = None
    poster_style: CollectionPosterStyle | None = None
    generated_style: ArtStyle | None = None
    generated_title_only: bool = False
    youtube_id: str | None = None
    youtube_id_source: ThemeIdSource | None = None
    youtube_title: str | None = None
    #: Seconds, as YouTube gives the video's length.
    youtube_duration: int | None = None
    #: The hash of the bytes the selection is, once Overture holds them; it
    #: versions the image Overture serves for the asset.
    content_hash: str | None = None
    #: The size of the image in place: the local file's, else the content's.
    width: int | None = None
    height: int | None = None
    #: Seconds a theme plays: the length of the audio Overture holds, else of
    #: the local file, else of the video.
    duration: int | None = None
    file: AssetFileRead | None = None
    deliveries: list[AssetDeliveryRead] = Field(default_factory=list[AssetDeliveryRead])


class TitleAssets(StrictBaseModel):
    """A title's or collection's poster, background and theme."""

    poster: AssetRead
    background: AssetRead
    theme: AssetRead


class ArtAssetSummary(StrictBaseModel):
    """Poster or background status and thumbnail identity in list views."""

    status: AssetStatus
    source: ArtSource | None = None
    width: int | None = None
    height: int | None = None
    file_hash: str | None = None
    url: str | None = None
    preview_url: str | None = None


class ThemeAssetSummary(StrictBaseModel):
    """Theme status, source, video identity and duration in list views."""

    status: AssetStatus
    youtube_id: str | None = None
    youtube_id_source: ThemeIdSource | None = None
    youtube_title: str | None = None
    duration: int | None = None


class TitleAssetsSummary(StrictBaseModel):
    """Compact poster, background and theme state for list views."""

    poster: ArtAssetSummary
    background: ArtAssetSummary
    theme: ThemeAssetSummary
