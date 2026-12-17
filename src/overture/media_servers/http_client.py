"""Shared HTTP plumbing for media-server API clients."""

lazy import asyncio
lazy import logging
lazy from abc import ABC, abstractmethod
lazy from collections import deque
lazy from collections.abc import AsyncIterator, Callable, Collection, Hashable
lazy from dataclasses import dataclass, field
lazy from typing import ClassVar, Unpack

lazy import httpx2

lazy from overture.catalog_contract.contract import is_object
lazy from overture.config import MediaServerConfig
lazy from overture.domain import ArtType, MediaServerState
lazy from overture.integrations.http import (
    ClientFactory,
    LazyClient,
    QueryParams,
    RequestOptions,
    create_client,
    request_with_retry,
)
lazy from overture.media_servers.adapters import ItemIdentity, ServerTheme
lazy from overture.media_servers.errors import (
    MediaServerError,
    MediaServerUnavailableError,
)
lazy from overture.media_servers.health import MediaServerHealthTracker
lazy from overture.media_servers.wire import Page
lazy from overture.schemas.art import ArtCandidate
lazy from overture.utils.cache import AsyncMemoizer
lazy from overture.utils.security import sanitise_error

logger = logging.getLogger(__name__)
#: Statuses a proxy or a server that is down answers with; any other status
#: is the server itself refusing one request.
_UNAVAILABLE_STATUS = frozenset({502, 503, 504})


@dataclass(slots=True)
class _ListingCheck[T]:
    """Validate the pages of one listing in order and count their rows."""

    page_size: int
    identity: Callable[[T], str] | None
    track_all_ids: bool
    require_total: bool
    count: int = 0
    seen: set[str] = field(default_factory=set[str])
    expected_total: int | None = None
    previous: list[T] | None = None

    def accept(self, page: Page[T]) -> None:
        """Reject a page that breaks the listing, then count its rows."""
        if len(page.items) > self.page_size:
            raise MediaServerError("Media server returned an oversized page")
        if self.require_total and page.total is None:
            raise MediaServerError("Media server returned no listing total")
        if page.offset is not None and page.offset != self.count:
            raise MediaServerError("Media server returned an unexpected page offset")
        if self.expected_total is not None and page.total != self.expected_total:
            raise MediaServerError(
                "Media-server listing changed during pagination; retry"
            )
        self.expected_total = page.total
        if not page.items and page.total is not None and self.count < page.total:
            raise MediaServerError("Media server returned an incomplete listing")
        if self.identity is None:
            if page.items and page.items == self.previous:
                raise MediaServerError("Media server repeated a page")
            self.previous = page.items
        else:
            if not self.track_all_ids:
                self.seen.clear()
            for item in page.items:
                key = self.identity(item)
                if not key or key in self.seen:
                    raise MediaServerError(
                        "Media server returned missing or duplicate item IDs"
                    )
                self.seen.add(key)
        self.count += len(page.items)
        if page.total is not None and self.count > page.total:
            raise MediaServerError("Media server returned an inconsistent item count")

    def complete(self, page: Page[T]) -> bool:
        """Return whether *page* ends the listing."""
        if page.total is not None:
            return self.count == page.total
        return len(page.items) < self.page_size


#: The most of a server's answer an error repeats.
_ANSWER_LENGTH = 200


def server_answer(response: httpx2.Response, *, secrets: tuple[str, ...] = ()) -> str:
    """What a server said as it refused a request, short and without secrets.

    A JSON problem's ``detail`` or ``title`` (Jellyfin's and Emby's ``Message``)
    is taken over its whole body; an HTML page says nothing worth repeating.
    *secrets*, such as the key the request was sent with, are removed by value,
    as a server may repeat them.
    """
    text = response.text.strip()
    if text.lstrip().lower().startswith(("<html", "<!doctype")):
        return ""
    try:
        body: object = response.json()
    except ValueError:
        body = None
    if is_object(body):
        text = str(
            body.get("detail") or body.get("title") or body.get("Message") or text
        )
    return sanitise_error(" ".join(text.split()), secrets=secrets)[:_ANSWER_LENGTH]


class MediaServerHttpClient(ABC):
    """Own one lazily built ``httpx2`` client and its GET/JSON conventions.

    Requests go to the user's own server unthrottled; transient failures
    are retried with backoff.
    """

    #: Rows per listing request, set from each server's measured cost per request.
    _PAGE_SIZE: ClassVar[int] = 100
    #: The query parameters naming a listing page's offset and size.
    _PAGE_PARAMETERS: ClassVar[tuple[str, str]]

    def __init__(
        self,
        *,
        server: MediaServerConfig,
        client_factory: ClientFactory = create_client,
        health: MediaServerHealthTracker | None = None,
    ) -> None:
        """Initialize the lazily created client and its response memoizer."""
        self.server = server
        self._client_factory = client_factory
        self._client = LazyClient(self._create_client, name="Media-server")
        self._cache: AsyncMemoizer[tuple[Hashable, ...]] = AsyncMemoizer()
        self.health = health or MediaServerHealthTracker()

    @property
    @abstractmethod
    def auth_headers(self) -> dict[str, str]:
        """The headers that authenticate a request to the server."""

    @abstractmethod
    async def _create_client(self) -> httpx2.AsyncClient:
        """Build a configured client for the concrete media server."""

    @abstractmethod
    async def find_item_id(self, item: ItemIdentity) -> str | None:
        """Find the server's ID of a library item."""

    @abstractmethod
    async def find_season_id(self, show_id: str, season_num: int) -> str | None:
        """Find the server's ID of one season of a show."""

    @abstractmethod
    async def get_art_candidates(
        self, item_id: str, art_type: ArtType
    ) -> list[ArtCandidate]:
        """Return the artwork the server offers for one slot."""

    @abstractmethod
    async def get_theme_songs(self, item_id: str) -> list[ServerTheme]:
        """Return the item's theme songs with the file each one plays."""

    @abstractmethod
    async def test_connection(self) -> bool:
        """Return whether the server answers with its identity."""

    async def get_client(self) -> httpx2.AsyncClient:
        """Get or initialize the httpx2 client asynchronously."""
        return await self._client.get()

    async def close(self) -> None:
        """Close the HTTP client."""
        await self._cache.close()
        await self._client.close()

    async def _get(self, path: str, **options: Unpack[RequestOptions]) -> object:
        """Perform a retrying GET request and return the decoded JSON body."""
        return self._json(await self._request("GET", path, **options))

    @staticmethod
    def _json(response: httpx2.Response) -> object:
        try:
            return response.json()
        except ValueError as exc:
            raise MediaServerError("Media server returned invalid JSON") from exc

    def _error(self, exc: httpx2.HTTPError) -> MediaServerError:
        """Return the safe failure a failed request becomes, noting the health."""
        logger.warning("%s request failed: %s", self.server.title, exc)
        if isinstance(exc, httpx2.HTTPStatusError):
            status = exc.response.status_code
            if status in {401, 403}:
                error = MediaServerError(
                    f"{self.server.title} rejected its credentials; "
                    f"check {self.server.variable('api_key')}"
                )
                self.health.record(MediaServerState.REJECTED, str(error))
                return error
            if status not in _UNAVAILABLE_STATUS:
                # The server answered: one request failed, not the server.
                self.health.record(MediaServerState.REACHABLE)
                answer = server_answer(
                    exc.response, secrets=(self.server.api_key.get_secret_value(),)
                )
                return MediaServerError(
                    f"{self.server.title} returned an unsuccessful response "
                    f"(HTTP {status})" + (f": {answer}" if answer else ""),
                    upstream_status_code=status,
                )
        unavailable = MediaServerUnavailableError(
            f"{self.server.title} is unavailable; check "
            f"{self.server.variable('url')} and that the server is running"
        )
        self.health.record(MediaServerState.UNREACHABLE, str(unavailable))
        return unavailable

    async def _request(
        self,
        method: str,
        path: str,
        *,
        answered: Collection[int] = (),
        idempotent: bool = False,
        **options: Unpack[RequestOptions],
    ) -> httpx2.Response:
        """Send a request; a failure raises, except the *answered* statuses."""
        client = await self.get_client()
        try:
            # Mutations may queue work or upload files; request_with_retry
            # never repeats them.
            response = await request_with_retry(
                client, method, path, idempotent=idempotent, **options
            )
            if response.status_code in answered:
                self.health.record(MediaServerState.REACHABLE)
                return response
            response.raise_for_status()
        except httpx2.HTTPError as exc:
            raise self._error(exc) from exc
        self.health.record(MediaServerState.REACHABLE)
        if method not in {"GET", "HEAD"}:
            self._cache.invalidate()
        return response

    async def _pages[T](
        self,
        path: str,
        *,
        params: QueryParams | None,
        parse: Callable[[object], Page[T]],
        identity: Callable[[T], str] | None,
    ) -> list[T]:
        """Collect a small listing for callers that need its complete result."""
        items: list[T] = []
        async for batch in self._page_batches(
            path, params=params, parse=parse, identity=identity
        ):
            items.extend(batch)
        return items

    async def _page_batches[T](
        self,
        path: str,
        *,
        params: QueryParams | None,
        parse: Callable[[object], Page[T]],
        identity: Callable[[T], str] | None,
        track_all_ids: bool = True,
        require_total: bool = False,
        prefetch: int = 0,
    ) -> AsyncIterator[list[T]]:
        """Validate page boundaries before handing each bounded batch to staging.

        With *prefetch*, up to that many later pages of a listing with a
        total are requested while earlier ones are processed. Their offsets
        follow the first page's length, so a later short page fails the
        listing; pages are still validated and yielded in order.
        """
        start_parameter, limit_parameter = self._PAGE_PARAMETERS

        async def fetch(offset: int) -> Page[T]:
            return parse(
                await self._get(
                    path,
                    params={
                        **(params or {}),
                        start_parameter: offset,
                        limit_parameter: self._PAGE_SIZE,
                    },
                )
            )

        check = _ListingCheck[T](
            self._PAGE_SIZE, identity, track_all_ids, require_total
        )
        stride = 0
        pending: deque[asyncio.Task[Page[T]]] = deque()
        try:
            while True:
                page = await (pending.popleft() if pending else fetch(check.count))
                check.accept(page)
                if prefetch and page.total is not None and check.count < page.total:
                    if not stride:
                        stride = len(page.items)
                    elif len(page.items) != stride:
                        raise MediaServerError(
                            "Media server returned an inconsistent page size"
                        )
                    offset = check.count + stride * len(pending)
                    while len(pending) < prefetch and offset < page.total:
                        pending.append(asyncio.create_task(fetch(offset)))
                        offset += stride
                if page.items:
                    yield page.items
                if check.complete(page):
                    return
        finally:
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
