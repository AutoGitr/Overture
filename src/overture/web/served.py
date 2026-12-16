"""The HTTP responses for what services serve: files and bytes, with their caching."""

lazy from typing import override

lazy from fastapi import Response
lazy from fastapi.responses import FileResponse
lazy from starlette.types import Receive, Scope, Send

lazy from overture.services.served import Keep, ServedBytes, ServedFile
lazy from overture.utils.threads import owned_thread

_CACHE_CONTROL = frozendict(
    {
        Keep.NEVER: "no-cache",
        Keep.A_WEEK: "max-age=604800",
        Keep.FOREVER: "private, max-age=31536000, immutable",
    }
)


def _headers(keep: Keep | None) -> dict[str, str] | None:
    return None if keep is None else {"Cache-Control": _CACHE_CONTROL[keep]}


class _CleanedFileResponse(FileResponse):
    """A file response that runs the file's cleanup once it is sent or fails."""

    def __init__(self, served: ServedFile) -> None:
        super().__init__(
            served.path,
            media_type=served.media_type,
            headers=_headers(served.keep),
            stat_result=served.stat,
            filename=served.filename,
        )
        self.served = served

    @override
    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            if self.served.cleanup is not None:
                await owned_thread(self.served.cleanup)


def file_response(served: ServedFile) -> FileResponse:
    """Send *served* from disk, removing what held it afterwards when it says how."""
    return _CleanedFileResponse(served)


def bytes_response(served: ServedBytes) -> Response:
    """Send the bytes *served* holds."""
    return Response(
        served.content, media_type=served.media_type, headers=_headers(served.keep)
    )
