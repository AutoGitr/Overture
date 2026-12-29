"""TMDB API client."""

lazy from collections.abc import Awaitable, Callable, Iterable, Mapping
lazy from dataclasses import dataclass
lazy from datetime import date
lazy from http import HTTPStatus
lazy from typing import Literal, override

lazy import httpx2
lazy from pydantic import BaseModel

lazy from overture.config import Settings
lazy from overture.domain import (
    ArtLanguageFilter,
    ArtSource,
    ArtType,
    CatalogMediaType,
    MediaType,
    TmdbChart,
    TmdbPersonRole,
    TmdbSearchBy,
)
lazy from overture.integrations.http import JsonClient
lazy from overture.integrations.tmdb_wire import (
    CollectionAnswer,
    CreditRecord,
    CreditsAnswer,
    DetailsAnswer,
    FoundRecord,
    ImageRecord,
    ImagesAnswer,
    ListPage,
    NamedRecord,
    NamesAnswer,
    PersonRecord,
    ResultsPage,
    TitleRecord,
)
lazy from overture.schemas.art import ArtCandidate
lazy from overture.utils.art_urls import art_preview_url
lazy from overture.utils.cache import AsyncMemoizer
lazy from overture.utils.errors import (
    NotFoundError,
    OvertureError,
    UpstreamError,
)

type _Params = Mapping[str, str | int]

#: The kinds of TMDB record a search by company or keyword names.
type TmdbNamedKind = Literal[TmdbSearchBy.COMPANY, TmdbSearchBy.KEYWORD]

#: The TMDB path segment for each media type.
_TMDB_KIND = frozendict({MediaType.MOVIE: "movie", MediaType.SHOW: "tv"})


@dataclass(frozen=True, slots=True)
class TmdbFacts:
    """What collection criteria test about a movie or show, named in English."""

    original_language: str | None
    origin_countries: tuple[str, ...]
    rating: float | None
    votes: int | None
    keywords: tuple[str, ...]
    companies: tuple[str, ...]
    networks: tuple[str, ...]
    #: Subscription services streaming the title in the requested region.
    streaming: tuple[str, ...]
    status: str | None
    last_aired: date | None
    #: The TMDB collection a movie belongs to.
    collection_id: int | None
    #: The title's IDs elsewhere, which complete what the media server names.
    imdb_id: str | None
    tvdb_id: int | None
    #: The titles of a show's seasons with episodes, by number.
    season_titles: Mapping[int, str | None]


def _folded(text: str | None) -> str:
    return (text or "").strip().casefold()


def _cast_role(credit: CreditRecord) -> TmdbPersonRole:
    """Tell an acting credit from an appearance as oneself."""
    character = _folded(credit.character)
    themselves = character in {
        "self",
        "himself",
        "herself",
        "themselves",
    } or character.startswith(("self ", "himself ", "herself "))
    return TmdbPersonRole.BIOGRAPHY if themselves else TmdbPersonRole.ACTOR


def _matches_crew_role(credit: CreditRecord, roles: frozenset[TmdbPersonRole]) -> bool:
    """Return whether a crew credit matches any requested person role."""
    department = _folded(credit.department)
    job = _folded(credit.job)
    if TmdbPersonRole.DIRECTOR in roles and (
        job == "director" or department == "directing"
    ):
        return True
    if TmdbPersonRole.WRITER in roles and (
        department == "writing"
        or job in {"writer", "screenplay", "story", "characters", "teleplay"}
    ):
        return True
    return TmdbPersonRole.PRODUCER in roles and (
        department == "production" or job in {"producer", "executive producer"}
    )


def _names(records: Iterable[NamedRecord]) -> tuple[str, ...]:
    """The names of a list of TMDB records, such as networks or keywords."""
    return tuple(record.name for record in records if record.name)


#: The TMDB path of each chart, per media type; absent where TMDB has none.
_CHART_PATHS: frozendict[tuple[MediaType, TmdbChart], str] = frozendict(
    {
        (MediaType.MOVIE, TmdbChart.POPULAR): "/movie/popular",
        (MediaType.MOVIE, TmdbChart.TOP_RATED): "/movie/top_rated",
        (MediaType.MOVIE, TmdbChart.NOW_PLAYING): "/movie/now_playing",
        (MediaType.MOVIE, TmdbChart.UPCOMING): "/movie/upcoming",
        (MediaType.MOVIE, TmdbChart.TRENDING_DAY): "/trending/movie/day",
        (MediaType.MOVIE, TmdbChart.TRENDING_WEEK): "/trending/movie/week",
        (MediaType.SHOW, TmdbChart.POPULAR): "/tv/popular",
        (MediaType.SHOW, TmdbChart.TOP_RATED): "/tv/top_rated",
        (MediaType.SHOW, TmdbChart.AIRING_TODAY): "/tv/airing_today",
        (MediaType.SHOW, TmdbChart.ON_THE_AIR): "/tv/on_the_air",
        (MediaType.SHOW, TmdbChart.TRENDING_DAY): "/trending/tv/day",
        (MediaType.SHOW, TmdbChart.TRENDING_WEEK): "/trending/tv/week",
    }
)


def chart_available(media_type: MediaType, chart: TmdbChart) -> bool:
    """Whether TMDB has the chart for the media type."""
    return (media_type, chart) in _CHART_PATHS


def _image_language_params(language_filter: ArtLanguageFilter) -> dict[str, str]:
    """Return TMDB image language query params for the configured filter."""
    if language_filter is ArtLanguageFilter.ALL:
        return {}
    return {"include_image_language": "en,null"}


def extract_art(images: Iterable[ImageRecord], art_type: ArtType) -> list[ArtCandidate]:
    """Return TMDB images as *art_type* candidates, largest first."""
    results = [
        ArtCandidate(
            url=image.url,
            preview_url=art_preview_url(image.url, art_type) or image.url,
            width=image.width,
            height=image.height,
            iso_639_1=image.iso_639_1,
            source=ArtSource.TMDB,
        )
        for image in images
        if image.url is not None
    ]
    results.sort(key=lambda candidate: candidate.area, reverse=True)
    return results


class TMDBClient(JsonClient):
    """Interface to the TMDB v3 API."""

    def __init__(
        self,
        *,
        app_config: Settings,
        transport: httpx2.AsyncBaseTransport | None = None,
    ) -> None:
        # The read access token rides in a header, so it never reaches a
        # URL, a log line or an error message.
        token = app_config.TMDB_READ_ACCESS_TOKEN.get_secret_value()
        super().__init__(
            "TMDB",
            base_url="https://api.themoviedb.org/3",
            headers={"Authorization": f"Bearer {token}"},
            transport=transport,
        )
        self._app_config = app_config
        #: Answers by the path and parameters asked for.
        self._cache: AsyncMemoizer[tuple[object, ...]] = AsyncMemoizer(maxsize=2_000)

    @override
    async def close(self) -> None:
        """Stop reads in flight, then close the HTTP client."""
        await self._cache.close()
        await super().close()

    @override
    def refused(self, status: int) -> OvertureError:
        """What an unsuccessful answer from TMDB means."""
        if status == HTTPStatus.NOT_FOUND:
            return NotFoundError("TMDB has no such record")
        if status == HTTPStatus.UNAUTHORIZED:
            return UpstreamError(
                "TMDB rejected its token; check TMDB_READ_ACCESS_TOKEN"
            )
        return super().refused(status)

    async def _get[AnswerT: BaseModel](
        self, answer: type[AnswerT], path: str, params: _Params | None = None
    ) -> AnswerT:
        """Return what TMDB serves at *path*, checked to be an *answer*.

        Raises:
            NotFoundError: When TMDB has no such record.
        """
        return await self.read(answer.model_validate_json, path, params=params)

    async def _get_found[AnswerT: BaseModel](
        self, answer: type[AnswerT], path: str, params: _Params | None = None
    ) -> AnswerT | None:
        """Return the *answer* at *path*, or ``None`` when TMDB has no such record."""
        try:
            return await self._get(answer, path, params)
        except NotFoundError:
            return None

    async def _cached[T, AnswerT: BaseModel](
        self,
        get: Callable[[type[AnswerT], str, _Params | None], Awaitable[T]],
        answer: type[AnswerT],
        path: str,
        params: _Params | None = None,
    ) -> T:
        """Return what *get* reads at *path*, asking TMDB once for a while."""
        key = (path, *sorted((params or {}).items()))
        return await self._cache.get_or_compute(key, get, answer, path, params)

    async def art_candidates(
        self,
        media_type: MediaType | CatalogMediaType,
        tmdb_id: int,
        art_type: ArtType,
        *,
        season_num: int | None = None,
        language_filter: ArtLanguageFilter = ArtLanguageFilter.EN_NULL,
    ) -> list[ArtCandidate]:
        """Return TMDB's *art_type* images of a title, or of one of its seasons."""
        kind = (
            "collection"
            if media_type == CatalogMediaType.COLLECTION
            else _TMDB_KIND[MediaType(media_type)]
        )
        path = f"/{kind}/{tmdb_id}"
        if art_type.owned_by_season:
            path = f"{path}/season/{season_num}"
        images = await self._cached(
            self._get,
            ImagesAnswer,
            f"{path}/images",
            _image_language_params(language_filter),
        )
        return extract_art(
            images.backdrops if art_type is ArtType.BACKGROUND else images.posters,
            art_type,
        )

    async def search(
        self, kind: Literal["movie", "tv", "collection"], query: str
    ) -> tuple[TitleRecord, ...]:
        """Return the first page of TMDB's title search for one kind."""
        data = await self._cached(
            self._get,
            ResultsPage[TitleRecord],
            f"/search/{kind}",
            {"query": query.casefold(), "include_adult": "false"},
        )
        return data.results

    async def get_details(
        self, media_type: MediaType, tmdb_id: int
    ) -> DetailsAnswer | None:
        """Return a movie or show with its external IDs, or ``None``."""
        kind = _TMDB_KIND[media_type]
        return await self._cached(
            self._get_found,
            DetailsAnswer,
            f"/{kind}/{tmdb_id}",
            {"append_to_response": "external_ids"},
        )

    async def get_collection(self, collection_id: int) -> CollectionAnswer | None:
        """Return a collection and its movies, or ``None``."""
        return await self._cached(
            self._get_found,
            CollectionAnswer,
            f"/collection/{collection_id}",
        )

    async def _list_page(self, list_id: int, page: int) -> ListPage:
        """One page of a public list: its details and the page's titles."""
        return await self._cached(
            self._get,
            ListPage,
            f"https://api.themoviedb.org/4/list/{list_id}",
            {"page": page},
        )

    async def list_titles(
        self, list_id: int, media_type: MediaType
    ) -> tuple[TitleRecord, ...]:
        """Read every public-list page, keeping the media type's titles in order."""
        found: dict[int, TitleRecord] = {}
        page = 1
        while True:
            data = await self._list_page(list_id, page)
            for item in data.results:
                if item.media_type == _TMDB_KIND[media_type]:
                    found.setdefault(item.tmdb_id, item)
            if page >= data.total_pages:
                return tuple(found.values())
            page += 1

    async def get_list_name(self, list_id: int) -> str | None:
        """A public list's name."""
        return (await self._list_page(list_id, 1)).name

    async def get_list_description(self, list_id: int) -> str | None:
        """The description of a public list."""
        return (await self._list_page(list_id, 1)).description

    async def get_chart_ids(
        self, media_type: MediaType, chart: TmdbChart, limit: int, region: str
    ) -> tuple[int, ...]:
        """The first *limit* titles of a chart, in chart order."""
        path = _CHART_PATHS[media_type, chart]
        ids: dict[int, None] = {}
        page = 1
        while len(ids) < limit:
            data = await self._cached(
                self._get,
                ResultsPage[TitleRecord],
                path,
                {"page": page, "region": region},
            )
            for item in data.results:
                ids.setdefault(item.tmdb_id, None)
            if page >= min(data.total_pages, 500):
                break
            page += 1
        return tuple(ids)[:limit]

    async def _english_names(
        self, kind: Literal["languages", "countries"]
    ) -> dict[str, str]:
        """TMDB's English name for each language or country code."""
        answer = await self._cached(
            self._get,
            NamesAnswer,
            f"/configuration/{kind}",
        )
        names: dict[str, str] = {}
        for entry in answer.root:
            code = entry.iso_639_1 if kind == "languages" else entry.iso_3166_1
            if code:
                names[code] = entry.english_name or code
        return names

    async def get_facts(
        self, media_type: MediaType, tmdb_id: int, region: str
    ) -> TmdbFacts | None:
        """Return what criteria test about a title, or ``None`` when TMDB lacks it."""
        kind = _TMDB_KIND[media_type]
        data = await self._get_found(
            DetailsAnswer,
            f"/{kind}/{tmdb_id}",
            # One request serves facts and external IDs alike.
            {"append_to_response": "keywords,watch/providers,external_ids"},
        )
        if not data:
            return None
        languages = await self._english_names("languages")
        countries = await self._english_names("countries")
        language = data.original_language
        offered = data.watch_providers.results.get(region.upper())
        return TmdbFacts(
            original_language=languages.get(language, language) if language else None,
            origin_countries=tuple(
                countries.get(code, code) for code in data.origin_country
            ),
            # TMDB rates a title without votes 0.
            rating=data.vote_average if data.vote_count else None,
            votes=data.vote_count,
            keywords=_names(data.keywords.keywords or data.keywords.results),
            companies=_names(data.production_companies),
            networks=_names(data.networks),
            streaming=tuple(
                provider.provider_name
                for provider in (offered.flatrate if offered else ())
                if provider.provider_name
            ),
            status=data.status,
            last_aired=data.last_air_date,
            collection_id=data.collection_id,
            imdb_id=data.imdb_id,
            tvdb_id=data.tvdb_id,
            season_titles=data.season_titles,
        )

    async def person_portraits(self, person_id: int) -> list[ArtCandidate]:
        """A person's profile photos, which make portrait collection posters."""
        images = await self._cached(
            self._get_found,
            ImagesAnswer,
            f"/person/{person_id}/images",
        )
        return extract_art(images.profiles if images else (), ArtType.POSTER)

    async def get_person(self, person_id: int) -> PersonRecord | None:
        """Return a TMDB person by ID, or ``None``."""
        return await self._cached(
            self._get_found,
            PersonRecord,
            f"/person/{person_id}",
        )

    async def search_people(self, query: str) -> tuple[PersonRecord, ...]:
        """Return the first page of TMDB's person search."""
        data = await self._cached(
            self._get,
            ResultsPage[PersonRecord],
            "/search/person",
            {"query": query.casefold(), "include_adult": "false"},
        )
        return data.results

    async def search_named(
        self, kind: TmdbNamedKind, query: str
    ) -> tuple[FoundRecord, ...]:
        """Return the first page of TMDB's company or keyword search."""
        data = await self._cached(
            self._get,
            ResultsPage[FoundRecord],
            f"/search/{kind}",
            {"query": query.casefold()},
        )
        return data.results

    async def get_named(self, kind: TmdbNamedKind, tmdb_id: int) -> FoundRecord | None:
        """Return a company or keyword by its TMDB ID, or ``None``."""
        return await self._cached(self._get_found, FoundRecord, f"/{kind}/{tmdb_id}")

    async def discover(
        self,
        media_type: MediaType,
        by: TmdbNamedKind,
        tmdb_id: int,
    ) -> tuple[TitleRecord, ...]:
        """Return the most popular titles of a company, or with a keyword."""
        kind = _TMDB_KIND[media_type]
        data = await self._cached(
            self._get,
            ResultsPage[TitleRecord],
            f"/discover/{kind}",
            {
                "sort_by": "popularity.desc",
                "include_adult": "false",
                "with_companies"
                if by is TmdbSearchBy.COMPANY
                else "with_keywords": str(tmdb_id),
            },
        )
        return data.results

    async def _person_credits(
        self, person_id: int, media_type: MediaType
    ) -> CreditsAnswer:
        """Return a person's ``cast`` and ``crew`` credits.

        Raises:
            NotFoundError: When TMDB has no such person, which is not the same as
                one without credits.
        """
        return await self._cached(
            self._get,
            CreditsAnswer,
            f"/person/{person_id}/{_TMDB_KIND[media_type]}_credits",
        )

    async def person_titles(
        self, person_id: int, media_type: MediaType
    ) -> tuple[TitleRecord, ...]:
        """Return every movie or show a person is credited in, newest first."""
        data = await self._person_credits(person_id, media_type)
        found = {credit.tmdb_id: credit for credit in (*data.cast, *data.crew)}
        return tuple(
            sorted(
                found.values(),
                key=lambda title: title.release_date or date.min,
                reverse=True,
            )
        )

    async def get_person_credits(
        self, person_id: int, media_type: MediaType, roles: frozenset[TmdbPersonRole]
    ) -> tuple[int, ...]:
        """Return the TMDB IDs of what *person_id* is credited for in *roles*."""
        data = await self._person_credits(person_id, media_type)
        found = {
            credit.tmdb_id: credit.released
            for credit in (
                *(credit for credit in data.cast if _cast_role(credit) in roles),
                *(credit for credit in data.crew if _matches_crew_role(credit, roles)),
            )
        }
        return tuple(sorted(found, key=lambda tmdb_id: (found[tmdb_id], tmdb_id)))

    async def test_connection(self) -> bool:
        """Return whether TMDB answers and accepts the token."""
        if not self._app_config.tmdb_configured:
            return False
        try:
            await self.send("GET", "/configuration")
        except OvertureError:
            return False
        return True
