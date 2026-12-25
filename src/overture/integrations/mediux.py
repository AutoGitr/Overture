"""Mediux's public API: the posters, backgrounds and Sets its creators share.

Mediux asks apps to send back the ``ETag`` of what they hold, to share requests
in flight, to remember a title it does not have and to stop while it
rate-limits them; every read goes through one place that does. No key is
needed, and nothing is sent but the IDs of the titles, Sets and images asked
about.
"""

lazy import asyncio
lazy import math
lazy import re
lazy from collections.abc import Iterable, Iterator
lazy from contextlib import aclosing
lazy from dataclasses import dataclass
lazy from http import HTTPStatus
lazy from pathlib import PurePosixPath
lazy from time import monotonic

lazy import httpx2
lazy from pydantic import ValidationError

lazy from overture.catalog_contract.contract import canonical_art_url
lazy from overture.domain import (
    ArtLanguageFilter,
    ArtSource,
    ArtType,
    CatalogMediaType,
    CollectionPosterStyle,
)
lazy from overture.integrations.http import (
    ClientFactory,
    LazyClient,
    RequestLimiter,
    create_client,
    retrying,
)
lazy from overture.integrations.mediux_wire import (
    AssetRecord,
    CollectionSet,
    Envelope,
    IndexEntry,
    IndexPart,
    MediuxAssets,
    MediuxImage,
    MovieDetails,
    MovieSet,
    SetRecord,
    ShowDetails,
    ShowSet,
)
lazy from overture.schemas.art import ArtCandidate
lazy from overture.utils.art_urls import art_preview_url
lazy from overture.utils.cache import MISSING, AsyncMemoizer, LRUCache
lazy from overture.utils.concurrency import in_order
lazy from overture.utils.errors import UnavailableError, UpstreamError
lazy from overture.utils.rate_limit import RateLimitPause, retry_after_seconds

_API = "https://api.mediux.io"
_ORIGINALS = "https://img.mediux.io/assets/original"
#: How Mediux marks an image without text.
_TEXTLESS = "xx"
#: Seconds to leave Mediux alone after a rate limit that names no time.
_UNNAMED_PAUSE = 600
#: Answers kept to be confirmed by their ``ETag`` rather than sent again.
_KEPT_ANSWERS = 500
#: Requests open at once.
_CONNECTIONS = 4
#: Seconds an index answers for: Mediux refreshes its own hourly.
_INDEX_SECONDS = 3600.0
#: Where a lookup's redirect leads: the title's own route.
_TITLE_PATH = re.compile(r"/[a-z]+/(\d+)/?")

#: A Set's contents, by whichever kind it is.
type MediuxSet = ShowSet | MovieSet | CollectionSet


@dataclass(frozen=True, slots=True)
class MediuxTitle:
    """A title or collection, as other services identify it to Mediux."""

    family: CatalogMediaType
    name: str
    year: int | None
    tmdb_id: int | None
    imdb_id: str | None = None
    tvdb_id: int | None = None

    def ids(self) -> Iterator[tuple[str, str | int]]:
        """Each provider that identifies it and its ID there, the surest first."""
        for provider, key in (
            ("tmdb", self.tmdb_id),
            ("imdb", self.imdb_id),
            ("tvdb", self.tvdb_id),
        ):
            if key is not None:
                yield provider, key


@dataclass(frozen=True, slots=True)
class ListedSet:
    """A Set a title can take art from."""

    collection: bool
    record: SetRecord


@dataclass(frozen=True, slots=True)
class _Kept:
    etag: str
    body: bytes


@dataclass(frozen=True, slots=True)
class _Index:
    """The titles of one family that have art, read from Mediux's index."""

    read_at: float
    ids: frozenset[int]
    names: frozenset[tuple[str, int | None]]

    def may_hold(self, title: MediuxTitle) -> bool:
        """Whether Mediux can have art for *title*.

        The index names titles by Mediux's own IDs. Those are TMDB's today,
        which Mediux does not promise, so a name and year count as well.
        """
        return (
            title.tmdb_id is None
            or title.tmdb_id in self.ids
            or (title.name.casefold(), title.year) in self.names
        )


def _offered(language: str | None, wanted: ArtLanguageFilter) -> bool:
    return wanted is ArtLanguageFilter.ALL or language in {None, _TEXTLESS, "en"}


def _original(image: MediuxImage) -> str:
    return f"{_ORIGINALS}/{image.id}.{image.extension}"


def mediux_candidate(
    image: MediuxImage, creator: str, art_type: ArtType, *, of_collection: bool
) -> ArtCandidate | None:
    """Return *image* as a candidate, or ``None`` when Overture cannot take it.

    Creators design a collection's poster for that collection, so it is an
    individual one.
    """
    try:
        url = canonical_art_url(_original(image))
    except ValueError:
        return None
    return ArtCandidate(
        url=url,
        preview_url=art_preview_url(url, art_type),
        width=image.width,
        height=image.height,
        iso_639_1=None if image.language == _TEXTLESS else image.language,
        source=ArtSource.MEDIUX,
        creator=creator,
        poster_style=CollectionPosterStyle.INDIVIDUAL
        if of_collection and art_type is ArtType.POSTER
        else None,
    )


class MediuxClient:
    """Read titles' art and Sets from Mediux, as its API asks apps to."""

    def __init__(
        self,
        *,
        app_version: str,
        client_factory: ClientFactory = create_client,
        limiter: RequestLimiter | None = None,
        fresh_seconds: float = 300,
    ) -> None:
        """Answer again for *fresh_seconds* without asking Mediux."""
        self._limiter = limiter or RequestLimiter(min_interval=0.1)
        self._pause = RateLimitPause[str]()
        #: Answers by path, none for what Mediux does not have.
        self._answers: AsyncMemoizer[str] = AsyncMemoizer(ttl_seconds=fresh_seconds)
        self._kept: LRUCache[str, _Kept] = LRUCache(_KEPT_ANSWERS)
        #: Each index chunk as it was last updated, by path.
        self._chunks: dict[str, tuple[str, tuple[IndexEntry, ...]]] = {}
        self._indexes: dict[CatalogMediaType, _Index] = {}
        self._indexing = asyncio.Lock()

        async def build() -> httpx2.AsyncClient:
            return client_factory(
                base_url=_API,
                headers={"User-Agent": f"Overture/{app_version}"},
                limits=httpx2.Limits(
                    max_connections=_CONNECTIONS,
                    max_keepalive_connections=_CONNECTIONS,
                ),
            )

        self._client = LazyClient(build, name="Mediux")

    async def close(self) -> None:
        """Stop reads in flight, then close the owned HTTP client."""
        await self._answers.close()
        await self._client.close()

    async def art_candidates(
        self,
        title: MediuxTitle,
        art_type: ArtType,
        *,
        season_num: int | None = None,
        language_filter: ArtLanguageFilter,
        ranked: bool = True,
    ) -> list[ArtCandidate]:
        """Return Mediux's *art_type* images of *title*, or of one of its seasons.

        *ranked* puts the art of the most downloaded Sets first, so the first
        of each slot come from one Set, and marks what :meth:`sets` leads to;
        without it they are in Mediux's order, which takes fewer requests.
        """
        mediux_id = await self.find(title)
        if mediux_id is None:
            return []
        path = f"/{title.family}s/{mediux_id}"
        if art_type.owned_by_season:
            show = await self._get(path, Envelope[ShowDetails])
            season = next(
                (
                    season
                    for season in (show.seasons if show else ())
                    if season.season_number == season_num
                ),
                None,
            )
            if season is None:
                return []
            art = await self._get(
                f"/seasons/{season.id}/assets", Envelope[MediuxAssets]
            )
        else:
            art = await self._get(f"{path}/assets", Envelope[MediuxAssets])
        if art is None:
            return []
        images = [
            image
            for image in (
                art.backdrops if art_type is ArtType.BACKGROUND else art.posters
            )
            if _offered(image.language, language_filter)
        ]
        listed: list[ListedSet] = []
        if ranked and images:
            listed = await self._listed(title.family, mediux_id)
            images = _by_downloads(images, listed)
        offered = {
            found.record.id
            for found in listed
            if _offered(found.record.language, language_filter)
        }
        in_collection = title.family is CatalogMediaType.COLLECTION
        return [
            candidate.model_copy(
                update={"in_set": image.set is not None and image.set.id in offered}
            )
            for image in images
            if (
                candidate := mediux_candidate(
                    image,
                    image.creator.username,
                    art_type,
                    of_collection=in_collection,
                )
            )
        ]

    async def sets(
        self, title: MediuxTitle, language_filter: ArtLanguageFilter
    ) -> list[ListedSet]:
        """Return the Sets with art for *title*, the most downloaded first.

        A movie's are its own and those of the collection it belongs to.
        """
        mediux_id = await self.find(title)
        if mediux_id is None:
            return []
        return [
            listed
            for listed in await self._listed(title.family, mediux_id)
            if _offered(listed.record.language, language_filter)
        ]

    async def set_contents(
        self, set_id: int, kind: CatalogMediaType
    ) -> MediuxSet | None:
        """Return the art a Set holds, or ``None`` when Mediux no longer has it."""
        path = f"/{kind}-set/{set_id}"
        if kind is CatalogMediaType.SHOW:
            return await self._get(path, Envelope[ShowSet])
        if kind is CatalogMediaType.MOVIE:
            return await self._get(path, Envelope[MovieSet])
        return await self._get(path, Envelope[CollectionSet])

    async def show_set_links(self, link: str) -> frozenset[str]:
        """Return the links of a show's art in the Set the image at *link* is in.

        Empty when it is in no show's Set, or Mediux no longer has it.
        """
        image = await self._get(
            f"/assets/{PurePosixPath(link).stem}", Envelope[AssetRecord]
        )
        if image is None or image.set is None or image.set.kind != "showSet":
            return frozenset()
        held = await self.set_contents(image.set.id, CatalogMediaType.SHOW)
        if not isinstance(held, ShowSet):
            return frozenset()
        show = held.show
        seasons = (season.poster for season in show.seasons)
        return frozenset(
            _original(art)
            for art in (show.poster, show.backdrop, *seasons)
            if art is not None
        )

    async def find(self, title: MediuxTitle) -> int | None:
        """Return Mediux's ID for *title*, or ``None`` when it has no such title."""
        index = self._indexes.get(title.family)
        if index is not None and _fresh(index) and not index.may_hold(title):
            return None
        for provider, key in title.ids():
            found = await self._answers.get_or_compute(
                path := f"/{title.family}s/{provider}/{key}", self._look_up, path
            )
            if found is not None:
                return found
        return None

    async def load_index(self, family: CatalogMediaType, titles: int) -> None:
        """Read which titles have art, when that is less work than asking each.

        For the next hour titles Mediux has nothing for are known without a
        request. Asking about *titles* one by one is left to the caller when
        the index comes in more parts than that. Parts that have not changed
        since they were last read are not read again.
        """
        async with self._indexing:
            index = self._indexes.get(family)
            if index is not None and _fresh(index):
                return
            parts = await self._get(f"/{family}s", Envelope[tuple[IndexPart, ...]])
            if parts is None or titles <= len(parts):
                return
            ids: set[int] = set()
            names: set[tuple[str, int | None]] = set()
            async with aclosing(
                in_order(parts, self._chunk, limit=_CONNECTIONS)
            ) as chunks:
                async for entries in chunks:
                    ids.update(entry.id for entry in entries)
                    names.update(
                        (entry.title.casefold(), entry.year) for entry in entries
                    )
            self._indexes[family] = _Index(
                monotonic(), frozenset(ids), frozenset(names)
            )

    async def _chunk(self, part: IndexPart) -> tuple[IndexEntry, ...]:
        held = self._chunks.get(part.path)
        if held is not None and held[0] == part.updated_at:
            return held[1]
        response = await self._send(part.path)
        entries = (
            ()
            if response is None
            else _parse(response.content, Envelope[tuple[IndexEntry, ...]])
        )
        self._chunks[part.path] = part.updated_at, entries
        return entries

    async def _listed(
        self, family: CatalogMediaType, mediux_id: int
    ) -> list[ListedSet]:
        """Every Set with art for a title, the most downloaded first."""
        own = await self._get(
            f"/{family}s/{mediux_id}/sets", Envelope[tuple[SetRecord, ...]]
        )
        shared: tuple[SetRecord, ...] | None = ()
        if family is CatalogMediaType.MOVIE:
            movie = await self._get(f"/movies/{mediux_id}", Envelope[MovieDetails])
            if movie is not None and movie.collection is not None:
                shared = await self._get(
                    f"/collections/{movie.collection.id}/sets",
                    Envelope[tuple[SetRecord, ...]],
                )
        in_collection = family is CatalogMediaType.COLLECTION
        return sorted(
            (
                *(
                    ListedSet(collection=in_collection, record=record)
                    for record in own or ()
                ),
                *(ListedSet(collection=True, record=record) for record in shared or ()),
            ),
            key=lambda listed: listed.record.download_count,
            reverse=True,
        )

    async def _look_up(self, path: str) -> int | None:
        response = await self._send(path)
        if response is None:
            return None
        location = httpx2.URL(response.headers.get("Location", "")).path
        found = _TITLE_PATH.fullmatch(location)
        if found is None:
            raise UpstreamError("Mediux answered a lookup without naming a title")
        return int(found[1])

    async def _get[T](self, path: str, shape: type[Envelope[T]]) -> T | None:
        """Return the data at *path*, or ``None`` when Mediux has none."""
        return await self._answers.get_or_compute(path, self._read, path, shape)

    async def _read[T](self, path: str, shape: type[Envelope[T]]) -> T | None:
        kept = self._kept.get(path)
        etag = None if kept is MISSING else kept.etag
        response = await self._send(path, etag=etag)
        if response is None:
            return None
        if kept is not MISSING and response.status_code == HTTPStatus.NOT_MODIFIED:
            return _parse(kept.body, shape)
        data = _parse(response.content, shape)
        if new := response.headers.get("ETag"):
            self._kept.set(path, _Kept(new, response.content))
        return data

    async def _send(
        self, path: str, *, etag: str | None = None
    ) -> httpx2.Response | None:
        """Return Mediux's answer, or ``None`` when it has nothing at *path*.

        Raises:
            UnavailableError: While Mediux rate-limits Overture, or is down.
            UpstreamError: When it cannot be reached or refuses the request.
        """
        if paused := self._pause.remaining(_API):
            raise UnavailableError(
                f"Mediux is limiting requests; try again in {math.ceil(paused)}s"
            )

        async def attempt() -> httpx2.Response:
            await self._limiter.wait(_API)
            client = await self._client.get()
            return await client.get(
                path, headers={"If-None-Match": etag} if etag else {}
            )

        try:
            response = await retrying(attempt, label=f"GET {path}")
        except httpx2.HTTPError as exc:
            raise UnavailableError("Mediux could not be reached") from exc
        status = response.status_code
        if status == HTTPStatus.TOO_MANY_REQUESTS:
            pause = self._pause.limited(
                _API, retry_after=retry_after_seconds(response) or _UNNAMED_PAUSE
            )
            raise UnavailableError(
                f"Mediux is limiting requests; try again in {pause}s"
            )
        if status == HTTPStatus.SERVICE_UNAVAILABLE:
            pause = self._pause.limited(_API, retry_after=retry_after_seconds(response))
            raise UnavailableError(f"Mediux is unavailable; try again in {pause}s")
        self._pause.succeeded(_API)
        if status in {HTTPStatus.NOT_FOUND, HTTPStatus.GONE}:
            return None
        if response.is_error:
            raise UpstreamError(f"Mediux returned HTTP {status}")
        return response


def _fresh(index: _Index) -> bool:
    return monotonic() - index.read_at < _INDEX_SECONDS


def _parse[T](body: bytes, shape: type[Envelope[T]]) -> T:
    try:
        return shape.model_validate_json(body).data
    except ValidationError as exc:
        raise UpstreamError("Mediux answered in a form Overture cannot read") from exc


def _by_downloads(
    images: Iterable[AssetRecord], sets: Iterable[ListedSet]
) -> list[AssetRecord]:
    """*images* by how often their Set was downloaded, then the largest first."""
    downloads = {listed.record.id: listed.record.download_count for listed in sets}
    return sorted(
        images,
        key=lambda image: (
            downloads.get(image.set.id, 0) if image.set else 0,
            image.width * image.height,
        ),
        reverse=True,
    )
