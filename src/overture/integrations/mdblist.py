"""MDBList JSON lists, resolved to TMDB IDs without fetching user URLs."""

lazy import re
lazy from typing import Self
lazy from urllib.parse import urlsplit

lazy import httpx2
lazy from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    TypeAdapter,
    ValidationError,
    model_validator,
)

lazy from ..config import Settings
lazy from ..domain import MediaType
lazy from ..utils.errors import PublicServiceError
lazy from .http import (
    ClientFactory,
    LazyClient,
    RequestLimiter,
    create_client,
    request_with_retry,
)


def mdblist_identifier(value: str) -> str:
    """Normalize a list ID or list URL to a fixed-origin API path."""
    value = value.strip()
    if "://" in value:
        parsed = urlsplit(value)
        if (
            parsed.scheme != "https"
            or parsed.netloc not in {"mdblist.com", "www.mdblist.com"}
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError("Use an MDBList list ID or an HTTPS mdblist.com list URL")
        path = parsed.path.strip("/")
        if path.startswith("lists/official"):
            raise ValueError(
                "MDBList's API does not serve its official lists; "
                "use a user list or franchise"
            )
        if path.startswith("franchises/"):
            raise ValueError(
                "MDBList's API does not serve its franchise pages; use a TMDB "
                "franchise condition, or an MDBList list of the franchise's titles"
            )
        value = path.removeprefix("lists/")
    if not re.fullmatch(r"[1-9][0-9]*|[A-Za-z0-9_-]+/[A-Za-z0-9_-]+", value):
        raise ValueError("Use an MDBList list ID or user/list identifier")
    return value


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


class MdblistList(BaseModel):
    """A public MDBList list that a search found."""

    id: int = Field(gt=0)
    name: str
    user_name: str | None = None
    items: int | None = None
    mediatype: str | None = None


_LIST_RESULTS: TypeAdapter[list[MdblistList]] = TypeAdapter(list[MdblistList])


class _ListInfo(BaseModel):
    description: str | None = None


# MDBList answers a list lookup with a one-element array.
_LIST_INFO: TypeAdapter[list[_ListInfo]] = TypeAdapter(list[_ListInfo])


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

    async def search_lists(self, query: str) -> list[MdblistList]:
        """Return the public lists MDBList names like *query*.

        Raises:
            PublicServiceError: 502 when MDBList cannot answer.
        """
        try:
            response = await request_with_retry(
                await self._client.get(),
                "GET",
                "/lists/search",
                params={"query": query},
                limiter=self._limiter,
            )
            response.raise_for_status()
            return _LIST_RESULTS.validate_python(response.json())
        except (httpx2.HTTPError, ValueError, ValidationError) as exc:
            raise PublicServiceError(502, "MDBList could not search lists") from exc

    async def description(self, identifier: str) -> str | None:
        """Return a list's description, if its author wrote one and a key is set.

        Raises:
            PublicServiceError: 502 when MDBList cannot answer.
        """
        if not self._config.mdblist_configured:
            return None
        try:
            response = await request_with_retry(
                await self._client.get(),
                "GET",
                f"/lists/{mdblist_identifier(identifier)}",
                limiter=self._limiter,
            )
            response.raise_for_status()
            found = _LIST_INFO.validate_python(response.json())
        except (httpx2.HTTPError, ValueError, ValidationError) as exc:
            raise PublicServiceError(
                502, "MDBList could not describe the list"
            ) from exc
        return (
            next((info.description.strip() for info in found if info.description), None)
            or None
        )

    async def tmdb_ids(self, identifier: str, media_type: MediaType) -> list[int]:
        """Return a complete list or fail before destructive membership changes."""
        if not self._config.MDBLIST_API_KEY.get_secret_value():
            raise PublicServiceError(
                409, "Set MDBLIST_API_KEY to sync MDBList collections"
            )
        identifier = mdblist_identifier(identifier)
        ids: dict[int, None] = {}
        previous: tuple[int, ...] | None = None
        for offset in range(0, 100000, 1000):
            try:
                response = await request_with_retry(
                    await self._client.get(),
                    "GET",
                    f"/lists/{identifier}/items",
                    params={
                        "limit": 1000,
                        "offset": offset,
                        "unified": "false",
                        "sort": "rank",
                        "order": "asc",
                    },
                    limiter=self._limiter,
                )
                response.raise_for_status()
                page = _ListPage.model_validate(response.json())
            except (httpx2.HTTPError, ValueError, ValidationError) as exc:
                raise PublicServiceError(
                    502, "MDBList could not return a complete list; membership was kept"
                ) from exc
            items = page.movies if media_type is MediaType.MOVIE else page.shows
            current = tuple(item.id for item in items)
            if current and current == previous:
                raise PublicServiceError(
                    502, "MDBList repeated a page; membership was kept"
                )
            ids.update(dict.fromkeys(current))
            if len(page.movies) + len(page.shows) < 1000:
                return list(ids)
            previous = current
        raise PublicServiceError(
            502, "MDBList exceeded the supported list size; membership was kept"
        )
