"""Download REST and WebSocket schemas."""

lazy from overture.domain import DownloadStatus, ServerAsset
lazy from overture.schemas.base import PublicText, StrictBaseModel


class DownloadTarget(StrictBaseModel):
    """The one asset a download fills: a title's, a season's or a collection's."""

    asset: ServerAsset
    #: The title, unless the asset is a collection's.
    media_item_id: int | None = None
    #: The season a season poster belongs to.
    season_id: int | None = None
    collection_id: int | None = None
    title: str
    #: Where the download comes from: the art's host, or YouTube.
    source: str


class DownloadEvent(StrictBaseModel):
    """One step of a download."""

    id: str
    status: DownloadStatus
    target: DownloadTarget
    #: Why it failed or was cancelled.
    error: PublicText | None = None
    percent: float | None = None
    stage: str | None = None
    #: While running: the step the download is on, counted from 1, of *steps*.
    step: int | None = None
    steps: int | None = None
    #: On completion: the download matched the local file, so nothing was written.
    unchanged: bool = False
