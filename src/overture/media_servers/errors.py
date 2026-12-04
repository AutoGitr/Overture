"""Safe provider failures shared by jobs and HTTP endpoints."""


class MediaServerError(ValueError):
    """A media server's failure, safe to show the user.

    Attributes:
        message: What went wrong, without credentials or private details.
        status_code: The HTTP status Overture answers with.
        upstream_status_code: The status the media server answered with, if any.
    """

    def __init__(
        self,
        message: str,
        *,
        status_code: int = 502,
        upstream_status_code: int | None = None,
    ) -> None:
        self.message = message
        self.status_code = status_code
        self.upstream_status_code = upstream_status_code
        super().__init__(message)
