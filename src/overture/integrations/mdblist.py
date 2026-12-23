"""MDBList JSON lists, resolved to TMDB IDs without fetching user URLs."""

lazy from typing import Self

lazy import httpx2
lazy from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    TypeAdapter,
    ValidationError,
    model_validator,
)

lazy from overture.config import Settings
lazy from overture.domain import Integration, MediaType
lazy from overture.integrations.http import (
    ClientFactory,
    LazyClient,
    QueryParams,
    RequestLimiter,
    create_client,
    request_with_retry,
)
lazy from overture.schemas.validators import mdblist_identifier
lazy from overture.utils.errors import ConflictError, UpstreamError

#: The most titles MDBList lists in one page.
_PAGE_SIZE = 1000


class _ListItem(BaseModel):
    model_config = ConfigDict(strict=True)

    id: int = Field(gt=0)


class _ListPage(BaseModel):
    movies: list[_ListItem] = Field(default_factory=list[_ListItem])
    shows: list[_ListItem] = Field(default_factory=list[_ListItem])

    @model_validator(mode="after")
    def _holds_contents(self) -> Self:
        # A body holding neither list is not a page of one.
        if not self.model_fields_set & {"movies", "shows"}:
            raise ValueError("Missing list contents")
        return self


_LIST_PAGE = TypeAdapter(_ListPage)


class MdblistList(BaseModel):
    """A public MDBList list that a search found."""

    id: int = Field(gt=0)
    name: str
    user_name: str | None = None
    items: int | None = None
    mediatype: str | None = None


_LIST_RESULTS = TypeAdapter(list[MdblistList])


class _ListInfo(BaseModel):
    description: str | None = None


# MDBList answers a list lookup with a one-element array.
_LIST_INFO = TypeAdapter(list[_ListInfo])


class MDBListClient:
    """Own the authenticated client and read bounded list pages in source order."""

    def __init__(
        self,
        *,
        app_config: Settings,
        client_factory: ClientFactory = create_client,
    ) -> None:
        self._config = app_config
        self._limiter = RequestLimiter()

        async def build() -> httpx2.AsyncClient:
            return client_factory(
                base_url="https://api.mdblist.com",
                params={"apikey": app_config.MDBLIST_API_KEY.get_secret_value()},
            )

        self._client = LazyClient(build, name="MDBList")

    async def close(self) -> None:
        """Close the owned HTTP client."""
        await self._client.close()

    async def _read[T](
        self,
        answer: TypeAdapter[T],
        path: str,
        params: QueryParams | None = None,
        *,
        failure: str,
    ) -> T:
        """Return what MDBList holds at *path*, checked to be an *answer*.

        Raises:
            ConflictError: When no key is set.
            UpstreamError: Saying *failure*, when MDBList cannot answer.
        """
        if not self._config.mdblist_configured:
            raise ConflictError(Integration.MDBLIST.setup)
        try:
            response = await request_with_retry(
                await self._client.get(),
                "GET",
                path,
                params=params,
                limiter=self._limiter,
            )
            response.raise_for_status()
            return answer.validate_json(response.content)
        except (httpx2.HTTPError, ValidationError) as exc:
            raise UpstreamError(failure) from exc

    async def search_lists(self, query: str) -> list[MdblistList]:
        """Return the public lists MDBList names like *query*."""
        return await self._read(
            _LIST_RESULTS,
            "/lists/search",
            {"query": query},
            failure="MDBList could not search lists",
        )

    async def description(self, identifier: str) -> str | None:
        """Return a list's description, if its author wrote one and a key is set."""
        if not self._config.mdblist_configured:
            return None
        found = await self._read(
            _LIST_INFO,
            f"/lists/{mdblist_identifier(identifier)}",
            failure="MDBList could not describe the list",
        )
        return next(
            (text for info in found if (text := (info.description or "").strip())), None
        )

    async def tmdb_ids(self, identifier: str, media_type: MediaType) -> list[int]:
        """Return a complete list or fail before destructive membership changes."""
        identifier = mdblist_identifier(identifier)
        ids: dict[int, None] = {}
        previous: tuple[int, ...] | None = None
        for offset in range(0, 100 * _PAGE_SIZE, _PAGE_SIZE):
            page = await self._read(
                _LIST_PAGE,
                f"/lists/{identifier}/items",
                {
                    "limit": _PAGE_SIZE,
                    "offset": offset,
                    "unified": "false",
                    "sort": "rank",
                    "order": "asc",
                },
                failure="MDBList could not return a complete list; membership was kept",
            )
            items = page.movies if media_type is MediaType.MOVIE else page.shows
            current = tuple(item.id for item in items)
            if current and current == previous:
                raise UpstreamError("MDBList repeated a page; membership was kept")
            ids.update(dict.fromkeys(current))
            if len(page.movies) + len(page.shows) < _PAGE_SIZE:
                return list(ids)
            previous = current
        raise UpstreamError(
            "MDBList exceeded the supported list size; membership was kept"
        )
