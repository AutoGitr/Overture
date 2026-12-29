"""MDBList JSON lists, resolved to TMDB IDs without fetching user URLs."""

lazy from typing import Self, Unpack, override

lazy import httpx2
lazy from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    TypeAdapter,
    model_validator,
)

lazy from overture.config import Settings
lazy from overture.domain import Integration, MediaType
lazy from overture.integrations.http import (
    JsonClient,
    RequestOptions,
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


class MDBListClient(JsonClient):
    """Own the authenticated client and read bounded list pages in source order."""

    def __init__(
        self,
        *,
        app_config: Settings,
        transport: httpx2.AsyncBaseTransport | None = None,
    ) -> None:
        super().__init__(
            "MDBList",
            base_url="https://api.mdblist.com",
            params={"apikey": app_config.MDBLIST_API_KEY.get_secret_value()},
            transport=transport,
        )
        self._config = app_config

    @override
    async def send(
        self, method: str, path: str, **options: Unpack[RequestOptions]
    ) -> bytes:
        """Send one request, as :meth:`JsonClient.send` does.

        Raises:
            ConflictError: When no key is set.
        """
        if not self._config.mdblist_configured:
            raise ConflictError(Integration.MDBLIST.setup)
        return await super().send(method, path, **options)

    async def search_lists(self, query: str) -> list[MdblistList]:
        """Return the public lists MDBList names like *query*."""
        return await self.read(
            _LIST_RESULTS.validate_json,
            "/lists/search",
            params={"query": query},
        )

    async def description(self, identifier: str) -> str | None:
        """Return a list's description, if its author wrote one and a key is set."""
        if not self._config.mdblist_configured:
            return None
        found = await self.read(
            _LIST_INFO.validate_json,
            f"/lists/{mdblist_identifier(identifier)}",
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
            page = await self.read(
                _LIST_PAGE.validate_json,
                f"/lists/{identifier}/items",
                params={
                    "limit": _PAGE_SIZE,
                    "offset": offset,
                    "unified": "false",
                    "sort": "rank",
                    "order": "asc",
                },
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
