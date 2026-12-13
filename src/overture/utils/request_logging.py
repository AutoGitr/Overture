"""One log line per HTTP request, and the boundary for unhandled errors."""

lazy import logging
lazy import re
lazy import secrets
lazy import time
lazy from http import HTTPStatus
lazy from urllib.parse import quote

lazy from starlette.datastructures import Headers, MutableHeaders
lazy from starlette.requests import ClientDisconnect
lazy from starlette.responses import JSONResponse
lazy from starlette.types import ASGIApp, Message, Receive, Scope, Send

lazy from overture.config import API_PREFIX
lazy from overture.utils.errors import OvertureError
lazy from overture.utils.http_security import MUTATING_METHODS

logger = logging.getLogger("overture.http")

REQUEST_ID_HEADER = "X-Request-ID"
#: Where a request's scope keeps the expected failure it is answered with.
_FAILURE = "overture.failure"
_REQUEST_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,64}")

_QUIET_PATHS = {f"{API_PREFIX}/health", f"{API_PREFIX}/ready"}
_QUIET_API_PARTS = (
    "/image/",
    "/local-image/",
    "/provider-art",
    "/provider-poster",
)


def request_log_level(method: str, path: str, status_code: int) -> int:
    """Rank a request by what it tells someone reading the log.

    Server failures are errors. Refused requests (forbidden, rate limited) are
    warnings, as they can signal misuse. Changes and other client errors are
    info. Reads, probes, images and the frontend's files are routine: debug.
    """
    if status_code >= HTTPStatus.INTERNAL_SERVER_ERROR:
        return logging.ERROR
    if status_code in {403, 429}:
        return logging.WARNING
    if (
        path in _QUIET_PATHS
        or not path.startswith(f"{API_PREFIX}/")
        or any(part in path for part in _QUIET_API_PARTS)
    ):
        return logging.DEBUG
    if status_code >= HTTPStatus.BAD_REQUEST or method in MUTATING_METHODS:
        return logging.INFO
    return logging.DEBUG


def _request_id(headers: Headers) -> str:
    """Return the caller's request ID when it is a plain token, else a new one.

    A reverse proxy's ID links its logs to Overture's; any other value is
    replaced, so the header can never inject text into a log line.
    """
    supplied = headers.get(REQUEST_ID_HEADER, "")
    return supplied if _REQUEST_ID_RE.fullmatch(supplied) else secrets.token_hex(4)


def note_failure(scope: Scope, failure: OvertureError) -> None:
    """Keep the expected failure a request is answered with, for its log line."""
    scope[_FAILURE] = failure


class _Exchange:
    """How one request ended: the status it was answered with, or its client leaving."""

    def __init__(self, scope: Scope, receive: Receive, send: Send) -> None:
        self.method: str = scope["method"]
        # Read before the app runs, which updates the scope as it routes.
        self.path: str = scope["path"]
        self.request_id = _request_id(Headers(scope=scope))
        self.status: int | None = None
        self.left = False
        self._scope = scope
        self._receive = receive
        self._send = send
        self._started = time.perf_counter()

    async def receive(self) -> Message:
        """Pass on what the client sends, noting when it leaves."""
        message = await self._receive()
        self.left = self.left or message["type"] == "http.disconnect"
        return message

    async def send(self, message: Message) -> None:
        """Pass on the answer, tagged with the request ID."""
        if message["type"] == "http.response.start":
            self.status = message["status"]
            MutableHeaders(scope=message)[REQUEST_ID_HEADER] = self.request_id
        await self._send(message)

    async def fail(self, scope: Scope, failure: Exception | None) -> None:
        """Answer with a sanitised 500, and log why."""
        await JSONResponse({"detail": "Internal server error"}, status_code=500)(
            scope, self.receive, self.send
        )
        self.log(failure, note="" if failure else ": no answer was sent")

    def log(self, failure: Exception | None = None, *, note: str = "") -> None:
        """Log the request once: by its answer's status, or as an error it raised.

        A server failure says why, as nobody may have read the answer.
        """
        status = self.status or 500
        expected: OvertureError | None = self._scope.get(_FAILURE)
        if expected is not None and status >= HTTPStatus.INTERNAL_SERVER_ERROR:
            cause = expected.__cause__
            note = f": {expected}" + (f" ({type(cause).__name__})" if cause else "")
        self._write(
            logging.ERROR
            if failure
            else request_log_level(self.method, self.path, status),
            f"{status}{note}",
            f" (request {self.request_id})"
            if failure or status >= HTTPStatus.BAD_REQUEST
            else "",
            failure,
        )

    def log_left(self) -> None:
        """Log a request whose client left before any answer: routine, not a failure."""
        self._write(logging.DEBUG, "client left", "", None)

    def _write(
        self, level: int, outcome: str, suffix: str, failure: Exception | None
    ) -> None:
        logger.log(
            level,
            "%s %s -> %s in %.1f ms%s",
            self.method,
            # Percent-encoded again, so a decoded control character cannot
            # forge a log line.
            quote(self.path),
            outcome,
            (time.perf_counter() - self._started) * 1000,
            suffix,
            exc_info=failure,
        )


class RequestLogging:
    """ASGI middleware: one log line per HTTP request, without its query or body.

    Every response carries an ``X-Request-ID``, which the log line names for
    failed requests. It is also the boundary for unhandled errors: one is
    logged here, once, with its traceback, and answered with a sanitised 500.
    A request whose client left before any answer is logged as such, not as
    an error, since nobody is there to receive one.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Run the request, then log how it ended."""
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        exchange = _Exchange(scope, receive, send)
        try:
            await self.app(scope, exchange.receive, exchange.send)
        except ClientDisconnect:
            exchange.log_left()
        except Exception as exc:
            if exchange.status is None:
                await exchange.fail(scope, exc)
                return
            # The answer is already on its way: log it, and let the server end
            # the response it cannot finish.
            exchange.log(exc)
            raise
        else:
            if exchange.status is not None:
                exchange.log()
            elif exchange.left:
                exchange.log_left()
            else:
                await exchange.fail(scope, None)
