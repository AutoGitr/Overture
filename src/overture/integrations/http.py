"""Shared HTTP clients: the factory, lazy ownership, rate limiting and retry."""

lazy import asyncio
lazy import logging
lazy import time
lazy from collections.abc import Awaitable, Callable, Mapping
lazy from dataclasses import dataclass
lazy from typing import Protocol, TypedDict, Unpack
lazy from urllib.parse import urlsplit

lazy import httpx2

lazy from overture.utils.cache import TimedRegistry
lazy from overture.utils.locks import KeyedLock
lazy from overture.utils.rate_limit import retry_after_seconds

logger = logging.getLogger(__name__)

_RETRY_DELAYS = (1.0, 2.0, 4.0)
_CONNECT_TIMEOUT = 10.0
_READ_TIMEOUT = 30.0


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


class ClientFactory(Protocol):
    """Builds an HTTP client; tests pass one that answers from a fake."""

    def __call__(self, **options: Unpack[ClientOptions]) -> httpx2.AsyncClient:
        """Return a client built with *options*."""
        ...


def create_client(**options: Unpack[ClientOptions]) -> httpx2.AsyncClient:
    """Create an httpx2.AsyncClient with the standard timeouts."""
    timeout = httpx2.Timeout(
        connect=_CONNECT_TIMEOUT,
        read=_READ_TIMEOUT,
        write=_READ_TIMEOUT,
        pool=_READ_TIMEOUT,
    )
    options.setdefault("limits", _LIMITS)
    return httpx2.AsyncClient(timeout=timeout, **options)


class RequestLimiter:
    """Bounded, per-host request spacing owned by an HTTP integration."""

    def __init__(
        self,
        *,
        min_interval: float = 0.2,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        max_hosts: int = 1000,
        idle_seconds: float = 300.0,
    ) -> None:
        self._min_interval = min_interval
        self._clock = clock
        self._sleep = sleep
        self._last_request: TimedRegistry[str, float] = TimedRegistry(
            maxsize=max_hosts,
            ttl_seconds=idle_seconds,
        )
        self._host_locks = KeyedLock[str]()

    async def wait(self, url: str) -> None:
        """Reserve the next request slot for this URL's host."""
        host = urlsplit(url).netloc
        if not host:
            return
        async with self._host_locks.acquire(host):
            now = self._clock()
            last = self._last_request.get(host, now)
            if last is not None and now - last < self._min_interval:
                await self._sleep(self._min_interval - (now - last))
            now = self._clock()
            self._last_request.set(host, now, now)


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


class RequestClient(Protocol):
    """Protocol for the subset of httpx2.AsyncClient used by retry helpers."""

    @property
    def request(self) -> Callable[..., Awaitable[httpx2.Response]]:
        """Send an HTTP request."""
        ...


class LazyClient:
    """One ``httpx2`` client, built on first use and rebuilt if it was closed.

    Owners call :meth:`close` once when they shut down; asking for the client
    afterwards is a programming error.
    """

    def __init__(
        self, build: Callable[[], Awaitable[httpx2.AsyncClient]], *, name: str
    ) -> None:
        self._build = build
        self._name = name
        self._client: httpx2.AsyncClient | None = None
        self._lock = asyncio.Lock()
        self._closed = False

    async def get(self) -> httpx2.AsyncClient:
        """Return the client, building it when there is none open."""
        async with self._lock:
            if self._closed:
                raise RuntimeError(f"{self._name} HTTP client is closed")
            if self._client is None or self._client.is_closed:
                self._client = await self._build()
            return self._client

    async def close(self) -> None:
        """Close the client for good."""
        async with self._lock:
            self._closed = True
            if self._client is not None and not self._client.is_closed:
                await self._client.aclose()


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


@dataclass(frozen=True, slots=True)
class Retry:
    """A result worth another attempt, and how long to wait before it."""

    wait: float
    reason: str


async def retrying[T](
    operation: Callable[[], Awaitable[T]],
    *,
    label: str,
    retry_delays: tuple[float, ...] = _RETRY_DELAYS,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    transient: tuple[type[Exception], ...] = _RETRYABLE_ERRORS,
    retry_result: Callable[[T, float], Awaitable[Retry | None]] | None = None,
) -> T:
    """Run *operation*, retrying transient failures with backoff.

    The *transient* errors are retried; *retry_result* may also ask for
    another attempt after a result. Whatever the last attempt returns or
    raises is the answer.

    Raises:
        httpx2.ReadTimeout: When the attempts take too long in all.
    """
    deadline = time.monotonic() + _RETRY_BUDGET_SECONDS
    try:
        async with asyncio.timeout(_RETRY_BUDGET_SECONDS):
            for number, delay in enumerate(retry_delays, start=1):
                try:
                    result = await operation()
                except transient as exc:
                    retry = Retry(delay, f"failed ({str(exc) or type(exc).__name__})")
                else:
                    verdict = (
                        await retry_result(result, delay) if retry_result else None
                    )
                    if verdict is None:
                        return result
                    retry = verdict
                logger.warning(
                    "%s %s; retry %d in %.0fs", label, retry.reason, number, retry.wait
                )
                if time.monotonic() + retry.wait >= deadline:
                    raise httpx2.ReadTimeout("HTTP retry deadline exceeded")
                await sleep(retry.wait)
            return await operation()
    except TimeoutError as exc:
        raise httpx2.ReadTimeout("HTTP retry deadline exceeded") from exc


async def _retry_response(response: httpx2.Response, delay: float) -> Retry | None:
    """Ask for another attempt after a rate limit or transient server error."""
    if response.status_code not in RETRYABLE_STATUS:
        return None
    retry_after = retry_after_seconds(response)
    wait = (
        delay
        if retry_after is None
        else min(_MAX_RETRY_AFTER_SECONDS, max(delay, retry_after))
    )
    await response.aclose()
    return Retry(wait, f"returned {response.status_code}")


async def request_with_retry(
    client: RequestClient,
    method: str,
    url: str,
    *,
    limiter: RequestLimiter | None = None,
    retry_delays: tuple[float, ...] = _RETRY_DELAYS,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    idempotent: bool = False,
    **options: Unpack[RequestOptions],
) -> httpx2.Response:
    """Make an HTTP request; reads are retried with backoff, writes never.

    A write the caller marks *idempotent*, such as asking a server to refresh
    an item, is retried like a read, since repeating it changes nothing.
    """

    async def attempt() -> httpx2.Response:
        if limiter is not None:
            await limiter.wait(url)
        return await client.request(method, url, **options)

    if method.upper() not in {"GET", "HEAD"} and not idempotent:
        return await attempt()
    # Logged without its query string, which can carry credentials.
    endpoint = urlsplit(url)._replace(query="", fragment="").geturl()
    return await retrying(
        attempt,
        label=f"{method} {endpoint}",
        retry_delays=retry_delays,
        sleep=sleep,
        retry_result=_retry_response,
    )
