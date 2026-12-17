"""Radarr and Sonarr v3 API client: tags, libraries and requested titles."""

lazy from collections.abc import Iterable, Sequence
lazy from dataclasses import dataclass
lazy from typing import Any, Literal, Unpack

lazy import httpx2
lazy from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    TypeAdapter,
    ValidationError,
)

lazy from overture.domain import Integration
lazy from overture.integrations.http import (
    ClientFactory,
    LazyClient,
    RequestLimiter,
    RequestOptions,
    create_client,
    request_with_retry,
)
lazy from overture.utils.errors import (
    ConflictError,
    NotFoundError,
    UnavailableError,
    UpstreamError,
)


@dataclass(frozen=True, slots=True)
class ArrTag:
    """One tag configured in Radarr or Sonarr."""

    id: int
    label: str


@dataclass(frozen=True, slots=True)
class ArrTagMatches:
    """External IDs of items carrying one or more Radarr or Sonarr tags."""

    tmdb_ids: tuple[int, ...] = ()
    tvdb_ids: tuple[int, ...] = ()
    imdb_ids: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ArrTitle:
    """A movie or series the Arr server holds, by its own and external IDs."""

    id: int
    tmdb_id: int | None
    tvdb_id: int | None
    imdb_id: str | None
    tags: frozenset[int]
    #: Its folder, as the Arr server sees it.
    path: str | None


@dataclass(frozen=True, slots=True)
class ArrOptions:
    """How a requested title is downloaded."""

    quality_profiles: tuple[ArrTag, ...]


@dataclass(frozen=True, slots=True)
class ArrRequest:
    """How titles are added."""

    root_folder: str
    quality_profile_id: int
    search: bool
    #: Tags every added title gets, by ID.
    tag_ids: tuple[int, ...] = ()


class _TagRecord(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: int = Field(gt=0)
    label: str = Field(min_length=1)


class _MediaRecord(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: int = 0
    tmdb_id: int | None = Field(default=None, validation_alias="tmdbId")
    tvdb_id: int | None = Field(default=None, validation_alias="tvdbId")
    imdb_id: str | None = Field(default=None, validation_alias="imdbId")
    tags: list[int] = Field(default_factory=list[int])
    path: str | None = None


_TAG_LIST = TypeAdapter(list[_TagRecord])
_MEDIA_LIST = TypeAdapter(list[_MediaRecord])


class _FolderRecord(BaseModel):
    model_config = ConfigDict(extra="ignore")

    path: str = Field(min_length=1)


class _ProfileRecord(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: int = Field(gt=0)
    name: str = Field(min_length=1)


_FOLDER_LIST = TypeAdapter(list[_FolderRecord])
_PROFILE_LIST = TypeAdapter(list[_ProfileRecord])
#: A lookup's results, whole, since an add sends one back as it came.
_LOOKUP = TypeAdapter(list[dict[str, Any]])


def _known[T](ids: Iterable[T | None]) -> tuple[T, ...]:
    """The IDs the server knows, each once; it writes 0 or an empty text for none."""
    return tuple(dict.fromkeys(value for value in ids if value))


class ArrClient:
    """Client for a Radarr or Sonarr v3 instance."""

    def __init__(
        self,
        *,
        kind: Literal[Integration.RADARR, Integration.SONARR],
        base_url: str,
        api_key: SecretStr,
        verify_tls: bool = True,
        client_factory: ClientFactory = create_client,
    ) -> None:
        self._kind = kind
        self._label = kind.value.capitalize()
        titles = "movie" if kind is Integration.RADARR else "series"
        self._endpoint = f"/api/v3/{titles}"
        self._configured = bool(base_url and api_key.get_secret_value())
        self._limiter = RequestLimiter()

        async def build() -> httpx2.AsyncClient:
            return client_factory(
                base_url=base_url,
                headers={"X-Api-Key": api_key.get_secret_value()},
                verify=verify_tls,
            )

        self._client = LazyClient(build, name=self._label)

    @property
    def configured(self) -> bool:
        """Whether this Arr instance has a URL and API key."""
        return self._configured

    async def close(self) -> None:
        """Close the owned HTTP client."""
        await self._client.close()

    async def _request(
        self, method: str, path: str, **options: Unpack[RequestOptions]
    ) -> object:
        """Send one request and return the JSON it answers, ``None`` for no body.

        Raises:
            ConflictError: When the server has no URL or API key.
            UpstreamError: When the server refuses the request, or answers no JSON.
            UnavailableError: When the server does not answer.
        """
        if not self._configured:
            setting = self._kind.value.upper()
            raise ConflictError(
                f"Set {setting}_URL and {setting}_API_KEY to use {self._label}"
            )
        try:
            response = await request_with_retry(
                await self._client.get(), method, path, limiter=self._limiter, **options
            )
            response.raise_for_status()
            return response.json() if response.content else None
        except httpx2.HTTPStatusError as exc:
            raise UpstreamError(
                f"{self._label} refused the request (HTTP {exc.response.status_code})"
            ) from exc
        except httpx2.HTTPError as exc:
            raise UnavailableError(
                f"Could not reach {self._label}: {type(exc).__name__}"
            ) from exc
        except ValueError as exc:
            raise UpstreamError(f"{self._label} returned an unreadable answer") from exc

    async def _read[T](
        self, answer: TypeAdapter[T], path: str, **options: Unpack[RequestOptions]
    ) -> T:
        """Return what the server holds at *path*, checked to be an *answer*."""
        data = await self._request("GET", path, **options)
        try:
            return answer.validate_python(data)
        except ValidationError as exc:
            raise UpstreamError(f"{self._label} returned an unreadable answer") from exc

    async def list_tags(self) -> list[ArrTag]:
        """Return all tags configured on the Arr server, sorted by label."""
        return sorted(
            (
                ArrTag(id=record.id, label=record.label.strip())
                for record in await self._read(_TAG_LIST, "/api/v3/tag")
            ),
            key=lambda tag: tag.label.casefold(),
        )

    async def external_ids_for_tags(self, tag_names: Sequence[str]) -> ArrTagMatches:
        """Return external IDs of movies or series matching any of *tag_names*."""
        wanted = {name.strip().casefold() for name in tag_names}
        tag_ids = {
            tag.id for tag in await self.list_tags() if tag.label.casefold() in wanted
        }
        if not tag_ids:
            return ArrTagMatches()
        tagged = [title for title in await self.titles() if title.tags & tag_ids]
        return ArrTagMatches(
            tmdb_ids=_known(title.tmdb_id for title in tagged),
            tvdb_ids=_known(title.tvdb_id for title in tagged),
            imdb_ids=_known(title.imdb_id for title in tagged),
        )

    async def options(self) -> ArrOptions:
        """The quality profiles requests can use, by name."""
        profiles = await self._read(_PROFILE_LIST, "/api/v3/qualityprofile")
        return ArrOptions(
            quality_profiles=tuple(
                sorted(
                    (ArrTag(id=profile.id, label=profile.name) for profile in profiles),
                    key=lambda profile: profile.label.casefold(),
                )
            ),
        )

    async def root_folders(self) -> list[str]:
        """The folders the server adds titles to."""
        folders = await self._read(_FOLDER_LIST, "/api/v3/rootfolder")
        return [folder.path for folder in folders]

    async def titles(self) -> list[ArrTitle]:
        """Every movie or series the server holds."""
        return [
            ArrTitle(
                id=record.id,
                tmdb_id=record.tmdb_id,
                tvdb_id=record.tvdb_id,
                imdb_id=record.imdb_id,
                tags=frozenset(record.tags),
                path=record.path,
            )
            for record in await self._read(_MEDIA_LIST, self._endpoint)
            if record.id > 0
        ]

    async def add(self, external_id: int, request: ArrRequest) -> None:
        """Add a movie by TMDB ID, or a series by TVDB ID, and maybe search for it.

        Only a lookup result with exactly that ID is added: a search can rank
        another title first, and adding it would request the wrong one.
        """
        if self._kind is Integration.RADARR:
            id_field = "tmdbId"
            options: dict[str, Any] = {"searchForMovie": request.search}
        else:
            id_field = "tvdbId"
            options = {"monitor": "all", "searchForMissingEpisodes": request.search}
        prefix = "tmdb" if self._kind is Integration.RADARR else "tvdb"
        results = await self._read(
            _LOOKUP,
            f"{self._endpoint}/lookup",
            params={"term": f"{prefix}:{external_id}"},
        )
        found = next(
            (result for result in results if result.get(id_field) == external_id),
            None,
        )
        if found is None:
            raise NotFoundError(f"{self._label} does not know this title")
        body: dict[str, Any] = {
            **found,
            "qualityProfileId": request.quality_profile_id,
            "rootFolderPath": request.root_folder,
            "monitored": True,
            "tags": sorted({*found.get("tags", ()), *request.tag_ids}),
            "addOptions": options,
        }
        if self._kind is Integration.SONARR:
            body["seasonFolder"] = True
        await self._request("POST", self._endpoint, json=body)

    async def tag_id(self, label: str) -> int:
        """The ID of a tag, created when the server lacks it."""
        for tag in await self.list_tags():
            if tag.label.casefold() == label.casefold():
                return tag.id
        try:
            created = _TagRecord.model_validate(
                await self._request("POST", "/api/v3/tag", json={"label": label})
            )
        except ValidationError as exc:
            raise UpstreamError(f"{self._label} returned an unreadable tag") from exc
        return created.id

    async def edit_tag(
        self, tag_id: int, title_ids: Sequence[int], *, add: bool
    ) -> None:
        """Add the tag to, or remove it from, the titles with these Arr IDs."""
        if not title_ids:
            return
        key = "movieIds" if self._kind is Integration.RADARR else "seriesIds"
        await self._request(
            "PUT",
            f"{self._endpoint}/editor",
            json={
                key: list(title_ids),
                "tags": [tag_id],
                "applyTags": "add" if add else "remove",
            },
        )
