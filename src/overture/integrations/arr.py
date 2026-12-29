"""Radarr and Sonarr v3 API client: tags, libraries and requested titles."""

lazy from collections.abc import Iterable, Sequence
lazy from dataclasses import dataclass
lazy from typing import Any, Literal, Unpack, override

lazy import httpx2
lazy from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    TypeAdapter,
)

lazy from overture.domain import Integration
lazy from overture.integrations.http import (
    JsonClient,
    RequestOptions,
)
lazy from overture.schemas.collections import ArrTagRead
lazy from overture.utils.errors import (
    ConflictError,
    NotFoundError,
)


@dataclass(frozen=True, slots=True)
class ArrTagMatches:
    """External IDs of items carrying one or more Radarr or Sonarr tags."""

    tmdb_ids: tuple[int, ...] = ()
    tvdb_ids: tuple[int, ...] = ()
    imdb_ids: tuple[str, ...] = ()


class ArrTitle(BaseModel):
    """A movie or series the Arr server holds, by its own and external IDs."""

    model_config = ConfigDict(frozen=True, validate_by_name=True)

    id: int = 0
    tmdb_id: int | None = Field(default=None, validation_alias="tmdbId")
    tvdb_id: int | None = Field(default=None, validation_alias="tvdbId")
    imdb_id: str | None = Field(default=None, validation_alias="imdbId")
    tags: frozenset[int] = frozenset()
    #: Its folder, as the Arr server sees it.
    path: str | None = None


@dataclass(frozen=True, slots=True)
class ArrRequest:
    """How titles are added."""

    root_folder: str
    quality_profile_id: int
    search: bool
    #: Tags every added title gets, by ID.
    tag_ids: tuple[int, ...] = ()


class _TagRecord(BaseModel):
    id: int = Field(gt=0)
    label: str = Field(min_length=1)


_TAG = TypeAdapter(_TagRecord)
_TAG_LIST = TypeAdapter(list[_TagRecord])
_TITLE_LIST = TypeAdapter(list[ArrTitle])


class _FolderRecord(BaseModel):
    path: str = Field(min_length=1)


class _ProfileRecord(BaseModel):
    id: int = Field(gt=0)
    name: str = Field(min_length=1)


_FOLDER_LIST = TypeAdapter(list[_FolderRecord])
_PROFILE_LIST = TypeAdapter(list[_ProfileRecord])
#: A lookup's results, whole, since an add sends one back as it came.
_LOOKUP = TypeAdapter(list[dict[str, Any]])


def _known[T](ids: Iterable[T | None]) -> tuple[T, ...]:
    """The IDs the server knows, each once; it writes 0 or an empty text for none."""
    return tuple(dict.fromkeys(value for value in ids if value))


class ArrClient(JsonClient):
    """Client for a Radarr or Sonarr v3 instance."""

    def __init__(
        self,
        *,
        kind: Literal[Integration.RADARR, Integration.SONARR],
        base_url: str,
        api_key: SecretStr,
        verify_tls: bool = True,
        transport: httpx2.AsyncBaseTransport | None = None,
    ) -> None:
        super().__init__(
            kind.value.capitalize(),
            base_url=base_url,
            headers={"X-Api-Key": api_key.get_secret_value()},
            verify=verify_tls,
            transport=transport,
        )
        self._kind = kind
        titles = "movie" if kind is Integration.RADARR else "series"
        self._endpoint = f"/api/v3/{titles}"
        self._configured = bool(base_url and api_key.get_secret_value())

    @property
    def configured(self) -> bool:
        """Whether this Arr instance has a URL and API key."""
        return self._configured

    @override
    async def send(
        self, method: str, path: str, **options: Unpack[RequestOptions]
    ) -> bytes:
        """Send one request, as :meth:`JsonClient.send` does.

        Raises:
            ConflictError: When the server has no URL or API key.
        """
        if not self._configured:
            raise ConflictError(self._kind.setup)
        return await super().send(method, path, **options)

    async def list_tags(self) -> list[ArrTagRead]:
        """Return all tags configured on the Arr server, sorted by label."""
        return sorted(
            (
                ArrTagRead(id=record.id, label=record.label.strip())
                for record in await self.read(_TAG_LIST.validate_json, "/api/v3/tag")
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

    async def quality_profiles(self) -> list[ArrTagRead]:
        """The quality profiles requests can use, by name."""
        profiles = await self.read(
            _PROFILE_LIST.validate_json, "/api/v3/qualityprofile"
        )
        return sorted(
            (ArrTagRead(id=profile.id, label=profile.name) for profile in profiles),
            key=lambda profile: profile.label.casefold(),
        )

    async def root_folders(self) -> list[str]:
        """The folders the server adds titles to."""
        folders = await self.read(_FOLDER_LIST.validate_json, "/api/v3/rootfolder")
        return [folder.path for folder in folders]

    async def titles(self) -> list[ArrTitle]:
        """Every movie or series the server holds."""
        titles = await self.read(_TITLE_LIST.validate_json, self._endpoint)
        return [title for title in titles if title.id > 0]

    async def add(self, external_id: int, request: ArrRequest) -> None:
        """Add a movie by TMDB ID, or a series by TVDB ID, and maybe search for it.

        Only a lookup result with exactly that ID is added: a search can rank
        another title first, and adding it would request the wrong one.
        """
        if self._kind is Integration.RADARR:
            source = "tmdb"
            options: dict[str, Any] = {"searchForMovie": request.search}
        else:
            source = "tvdb"
            options = {"monitor": "all", "searchForMissingEpisodes": request.search}
        results = await self.read(
            _LOOKUP.validate_json,
            f"{self._endpoint}/lookup",
            params={"term": f"{source}:{external_id}"},
        )
        found = next(
            (result for result in results if result.get(f"{source}Id") == external_id),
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
        await self.send("POST", self._endpoint, json=body)

    async def tag_id(self, label: str) -> int:
        """The ID of a tag, created when the server lacks it."""
        for tag in await self.list_tags():
            if tag.label.casefold() == label.casefold():
                return tag.id
        created = await self.read(
            _TAG.validate_json, "/api/v3/tag", method="POST", json={"label": label}
        )
        return created.id

    async def edit_tag(
        self, tag_id: int, title_ids: Sequence[int], *, add: bool
    ) -> None:
        """Add the tag to, or remove it from, the titles with these Arr IDs."""
        if not title_ids:
            return
        key = "movieIds" if self._kind is Integration.RADARR else "seriesIds"
        await self.send(
            "PUT",
            f"{self._endpoint}/editor",
            json={
                key: list(title_ids),
                "tags": [tag_id],
                "applyTags": "add" if add else "remove",
            },
        )
