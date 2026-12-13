"""Safe provider failures shared by jobs and HTTP endpoints."""

lazy from overture.utils.errors import UnavailableError, UpstreamError


class MediaServerError(UpstreamError):
    """A media server failed the request, without credentials or private details.

    Attributes:
        upstream_status_code: The status the media server answered with, if any.
    """

    def __init__(
        self, message: str, *, upstream_status_code: int | None = None
    ) -> None:
        self.upstream_status_code = upstream_status_code
        super().__init__(message)


class MediaServerUnavailableError(MediaServerError, UnavailableError):
    """A media server cannot be reached, or cannot answer now."""
