"""Requesting the titles a collection's lists hold and the library lacks."""

lazy from types import SimpleNamespace
lazy from typing import Any, cast, override

lazy import pytest

lazy from overture.db.models.settings import AppSettings
lazy from overture.domain import MediaType
lazy from overture.integrations.arr import ArrRequest, ArrTitle
lazy from overture.repositories.collection_items import CollectionItem
lazy from overture.schemas.criteria import FilterGroup, SourceCondition, TmdbItemSource
lazy from overture.services.collections.member_effects import MemberEffects
lazy from overture.utils.errors import InvalidRequestError, UpstreamError

#: TMDB ID to TVDB ID, as TMDB knows them.
TVDB = {1: 101, 2: 102, 3: 103, 4: None}


class Sonarr:
    """A Sonarr holding one show of the library, which refuses another."""

    def __init__(self) -> None:
        self.added: list[tuple[int, ArrRequest]] = []
        self.configured = True

    async def titles(self) -> list[ArrTitle]:
        return [
            ArrTitle(
                id=1,
                tmdb_id=1,
                tvdb_id=101,
                imdb_id=None,
                tags=frozenset(),
                path="/tv/First",
            )
        ]

    async def root_folders(self) -> list[str]:
        return ["/tv"]

    async def tag_id(self, _label: str) -> int:
        return 7

    async def add(self, external_id: int, request: ArrRequest) -> None:
        if external_id == 103:
            raise UpstreamError("Sonarr refused the request (HTTP 400)")
        self.added.append((external_id, request))


class Tmdb:
    """TMDB knowing the shows of ``TVDB``, and failing on one more."""

    async def get_details(self, _media_type: MediaType, tmdb_id: int) -> Any:
        if tmdb_id == 5:
            raise UpstreamError("Could not reach TMDB")
        return SimpleNamespace(tvdb_id=TVDB[tmdb_id])


class Sources:
    """The sources of a collection, with one Sonarr."""

    def __init__(self, sonarr: Sonarr) -> None:
        self._sonarr = sonarr

    def arr(self, media_type: MediaType) -> Sonarr:
        assert media_type is MediaType.SHOW
        return self._sonarr


async def _request(sonarr: Sonarr, ids: list[int], *, profile: int | None = 4) -> Any:
    effects = MemberEffects(
        sources=cast("Any", Sources(sonarr)),
        tmdb=cast("Any", Tmdb()),
    )
    library = [cast("CollectionItem", SimpleNamespace(tmdb_id=1, tvdb_id=101))]
    return await effects.request(
        MediaType.SHOW,
        ids,
        library,
        AppSettings(sonarr_quality_profile_id=profile, sonarr_search=True),
    )


async def test_shows_are_requested_by_tvdb_id_and_failures_leave_the_rest() -> None:
    sonarr = Sonarr()

    result = await _request(sonarr, [1, 2, 3, 4, 5])

    assert (result.present, result.requested) == (1, 1)
    request = ArrRequest("/tv", quality_profile_id=4, search=True, tag_ids=(7,))
    assert sonarr.added == [(102, request)]
    assert result.errors == [
        "TMDB 3: Sonarr refused the request (HTTP 400)",
        "TMDB 4 has no TVDB ID for Sonarr",
        "TMDB 5: Could not reach TMDB",
    ]


async def test_a_request_needs_a_quality_profile_only_to_add_a_show() -> None:
    assert (await _request(Sonarr(), [1], profile=None)).present == 1
    with pytest.raises(InvalidRequestError, match="Sonarr quality profile"):
        await _request(Sonarr(), [2], profile=None)


async def test_a_title_tmdb_no_longer_knows_is_not_listed_as_missing() -> None:
    class Forgotten(Tmdb):
        @override
        async def get_details(self, _media_type: MediaType, tmdb_id: int) -> Any:
            return None

    class Listed(Sources):
        async def tmdb_ids(self, *_args: object, **_kwargs: object) -> list[int]:
            return [2]

    sonarr = Sonarr()
    sonarr.configured = False
    effects = MemberEffects(
        sources=cast("Any", Listed(sonarr)), tmdb=cast("Any", Forgotten())
    )

    missing = await effects.missing(
        FilterGroup(conditions=[SourceCondition(source=TmdbItemSource(tmdb_ids=[2]))]),
        MediaType.SHOW,
        [],
        region="US",
    )

    assert missing.titles == []
