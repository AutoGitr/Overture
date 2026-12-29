"""Shared HTTP clients: how they are built, asked and retried."""

lazy import asyncio
lazy import logging
lazy from collections.abc import Awaitable, Callable, Mapping
lazy from typing import TypedDict, Unpack
lazy from urllib.parse import urlsplit

lazy import httpx2
lazy from pydantic import ValidationError

lazy from overture.utils.errors import OvertureError, UnavailableError, UpstreamError
lazy from overture.utils.rate_limit import retry_after_seconds

logger = logging.getLogger(__name__)

_RETRY_DELAYS = (1.0, 2.0, 4.0)
_TIMEOUT = httpx2.Timeout(30, connect=10)


#: Connections a client keeps unless its caller needs more.
_LIMITS = httpx2.Limits(max_connections=16, max_keepalive_connections=8)


class ClientOptions(TypedDict, total=False):
    """What a caller sets on a client; the timeouts are always the standard."""

    base_url: str
    headers: Mapping[str, str]
    #: Query parameters every request sends, such as a key an API reads there.
    params: Mapping[str, str]
    verify: bool
    follow_redirects: bool
    limits: httpx2.Limits
    #: What answers in place of the network, in tests.
    transport: httpx2.AsyncBaseTransport | None


def create_client(**options: Unpack[ClientOptions]) -> httpx2.AsyncClient:
    """Create an httpx2.AsyncClient with the standard timeouts."""
    options.setdefault("limits", _LIMITS)
    return httpx2.AsyncClient(timeout=_TIMEOUT, **options)


#: A query's parameters; ``None`` leaves a parameter without a value.
type QueryParams = Mapping[str, str | int | float | bool | None]


class RequestOptions(TypedDict, total=False):
    """What a request carries beyond its method and address."""

    params: QueryParams | None
    json: object
    content: bytes
    headers: Mapping[str, str]
    #: Seconds, in place of the client's own limit.
    timeout: float


#: Network failures worth another attempt.
_RETRYABLE_ERRORS = (
    httpx2.ConnectTimeout,
    httpx2.ReadTimeout,
    httpx2.ConnectError,
    httpx2.RemoteProtocolError,
)
#: Responses worth another attempt: rate limits and transient server failures.
RETRYABLE_STATUS = frozenset({429, 500, 502, 503, 504})
#: Longest a retried operation may take in all, waits included.
_RETRY_BUDGET_SECONDS = 120
#: Longest a server's ``Retry-After`` may hold a retry back.
_MAX_RETRY_AFTER_SECONDS = 30


async def retrying[T](
    operation: Callable[[], Awaitable[T]],
    *,
    label: str,
    retry_delays: tuple[float, ...] = _RETRY_DELAYS,
    transient: tuple[type[Exception], ...] = _RETRYABLE_ERRORS,
) -> T:
    """Run *operation*, retrying its *transient* errors with backoff.

    An answer's ``Retry-After`` lengthens the wait. Whatever the last attempt
    returns or raises is the answer.

    Raises:
        httpx2.ReadTimeout: When the attempts take too long in all.
    """
    try:
        async with asyncio.timeout(_RETRY_BUDGET_SECONDS):
            for number, delay in enumerate(retry_delays, start=1):
                try:
                    return await operation()
                except transient as exc:
                    wait, reason = delay, str(exc) or type(exc).__name__
                    if isinstance(exc, httpx2.HTTPStatusError):
                        # Its text holds the address, which can carry credentials.
                        reason = f"HTTP {exc.response.status_code}"
                        asked = retry_after_seconds(exc.response) or 0
                        wait = min(_MAX_RETRY_AFTER_SECONDS, max(delay, asked))
                logger.warning(
                    "%s failed (%s); retry %d in %.0fs", label, reason, number, wait
                )
                await asyncio.sleep(wait)
            return await operation()
    except TimeoutError as exc:
        raise httpx2.ReadTimeout("HTTP retry deadline exceeded") from exc


async def request_with_retry(
    client: httpx2.AsyncClient,
    method: str,
    url: str,
    *,
    retry_delays: tuple[float, ...] = _RETRY_DELAYS,
    idempotent: bool = False,
    **options: Unpack[RequestOptions],
) -> httpx2.Response:
    """Make an HTTP request; reads are retried with backoff, writes never.

    A write the caller marks *idempotent*, such as asking a server to refresh
    an item, is retried like a read, since repeating it changes nothing.

    Raises:
        httpx2.HTTPStatusError: When every attempt gets a rate limit or a
            transient server failure.
    """
    if method.upper() not in {"GET", "HEAD"} and not idempotent:
        return await client.request(method, url, **options)

    async def attempt() -> httpx2.Response:
        response = await client.request(method, url, **options)
        if response.status_code in RETRYABLE_STATUS:
            response.raise_for_status()
        return response

    # Logged without its query string, which can carry credentials.
    endpoint = urlsplit(url)._replace(query="", fragment="").geturl()
    return await retrying(
        attempt,
        label=f"{method} {endpoint}",
        retry_delays=retry_delays,
        transient=(*_RETRYABLE_ERRORS, httpx2.HTTPStatusError),
    )


class JsonClient:
    """Another service's JSON API, whose failures are Overture's own errors."""

    def __init__(self, label: str, **options: Unpack[ClientOptions]) -> None:
        """Ask the service users know as *label* through a client of its own."""
        self._label = label
        self._http = create_client(**options)

    async def close(self) -> None:
        """Close the HTTP client for good."""
        await self._http.aclose()

    def refused(self, status: int) -> OvertureError:
        """What an unsuccessful answer from the service means."""
        return UpstreamError(f"{self._label} refused the request (HTTP {status})")

    async def send(
        self, method: str, path: str, **options: Unpack[RequestOptions]
    ) -> bytes:
        """Send one request and return the body it is answered with.

        Raises:
            OvertureError: As :meth:`refused` says, when the service refuses.
            UnavailableError: When the service does not answer.
        """
        try:
            response = await request_with_retry(self._http, method, path, **options)
            response.raise_for_status()
        except httpx2.HTTPStatusError as exc:
            raise self.refused(exc.response.status_code) from exc
        except httpx2.HTTPError as exc:
            raise UnavailableError(
                f"Could not reach {self._label}: {type(exc).__name__}"
            ) from exc
        return response.content

    async def read[T](
        self,
        parse: Callable[[bytes], T],
        path: str,
        *,
        method: str = "GET",
        **options: Unpack[RequestOptions],
    ) -> T:
        """Return what the service answers at *path*, as *parse* checks and reads it.

        Raises:
            UpstreamError: When the answer is not what *parse* expects.
        """
        body = await self.send(method, path, **options)
        try:
            return parse(body)
        except ValidationError as exc:
            raise UpstreamError(f"{self._label} returned an unreadable answer") from exc
