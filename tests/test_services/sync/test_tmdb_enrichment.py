"""Reading what TMDB says about each title during a sync."""

lazy from collections.abc import Awaitable, Callable
lazy from datetime import date, timedelta
lazy from typing import override

lazy import pytest
lazy from pydantic import SecretStr
lazy from sqlmodel import select

lazy from overture.config import Settings
lazy from overture.db.ledger import (
    read_asset,
)
lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.models.season import Season
lazy from overture.db.session import Database
lazy from overture.domain import (
    ArtType,
    JobKind,
    JobOutcome,
    MediaType,
    ServerAsset,
    TermKind,
)
lazy from overture.integrations.tmdb import TMDBClient, TmdbFacts
lazy from overture.repositories.seasons import SeasonRepository
lazy from overture.repositories.terms import TermRepository
lazy from overture.schemas.job_log import JobLogEntry
lazy from overture.services.sync import tmdb_enrichment
lazy from overture.services.sync.tmdb_enrichment import REFRESH_AFTER, TmdbEnrichment
lazy from overture.utils.errors import UpstreamError
lazy from overture.utils.time import utc_now
lazy from tests.helpers.asset_run_helpers import enable_catalog
lazy from tests.helpers.factories import (
    catalog_entry,
    seed_asset,
)
lazy from tests.helpers.media_servers import (
    served_item,
)
lazy from tests.helpers.runtime_helpers import (
    JobProbe,
)


def _facts(tmdb_id: int) -> TmdbFacts:
    return TmdbFacts(
        original_language="English",
        origin_countries=("United States of America",),
        rating=7.5,
        votes=1200,
        keywords=("christmas",),
        companies=("Studio",),
        networks=("HBO",) if tmdb_id == 4 else (),
        streaming=("Netflix",),
        status="Ended",
        last_aired=date(2020, 5, 1) if tmdb_id == 4 else None,
        collection_id=10 if tmdb_id == 1 else None,
        imdb_id=f"tt{tmdb_id:07d}",
        tvdb_id=None,
        season_titles={0: "Specials", 1: "Season One"} if tmdb_id == 4 else {},
    )


async def _known(tmdb_id: int) -> TmdbFacts | None:
    return _facts(tmdb_id)


async def _unknown(_tmdb_id: int) -> TmdbFacts | None:
    return None


class FakeTmdb(TMDBClient):
    """TMDB answering with :attr:`answer`, and recording what it was asked for."""

    def __init__(self) -> None:
        self.asked: list[int] = []
        self.answer: Callable[[int], Awaitable[TmdbFacts | None]] = _known

    @override
    async def get_facts(
        self, media_type: MediaType, tmdb_id: int, region: str
    ) -> TmdbFacts | None:
        assert region == "US"
        self.asked.append(tmdb_id)
        return await self.answer(tmdb_id)


@pytest.fixture
def tmdb() -> FakeTmdb:
    return FakeTmdb()


@pytest.fixture
def enrichment(
    app_config: Settings, database: Database, tmdb: FakeTmdb
) -> TmdbEnrichment:
    """The enrichment of an instance that has a TMDB key."""
    app_config.TMDB_READ_ACCESS_TOKEN = SecretStr("key")
    return TmdbEnrichment(app_config=app_config, database=database, tmdb_client=tmdb)


async def test_enrichment_reads_new_rematched_and_old_titles_once(
    *,
    enrichment: TmdbEnrichment,
    tmdb: FakeTmdb,
    database: Database,
) -> None:
    now = utc_now()
    async with database.write_session() as session:
        session.add_all(
            [
                MediaItem(media_type=MediaType.MOVIE, title="A", tmdb_id=1),
                MediaItem(
                    media_type=MediaType.MOVIE, title="B", tmdb_id=2, imdb_id="tt9"
                ),
                MediaItem(
                    media_type=MediaType.MOVIE,
                    title="Checked",
                    tmdb_id=3,
                    tmdb_checked_id=3,
                    tmdb_checked_at=now,
                ),
                served_item(
                    media_type=MediaType.SHOW,
                    title="Show",
                    tmdb_id=4,
                    server_item_id="show",
                ),
                MediaItem(
                    media_type=MediaType.MOVIE,
                    title="Old",
                    tmdb_id=5,
                    tmdb_checked_id=5,
                    tmdb_checked_at=now - REFRESH_AFTER - timedelta(hours=1),
                ),
            ]
        )

    job = JobProbe(JobKind.SYNC, database).job
    assert await enrichment.run(job) == 4
    assert await enrichment.run(job) == 0

    assert sorted(tmdb.asked) == [1, 2, 4, 5]
    async with database.read_session() as session:
        items = {
            item.title: item for item in (await session.exec(select(MediaItem))).all()
        }
        held = await TermRepository(session).held([1, 2, 3, 4, 5])
        values = {title: held.get(item.id or 0, {}) for title, item in items.items()}
    assert items["A"].tmdb_collection_id == 10
    assert values["A"][TermKind.TMDB_KEYWORD] == ["christmas"]
    # TMDB completes the IDs a title lacks and never replaces the server's.
    assert items["A"].imdb_id == "tt0000001"
    assert items["B"].imdb_id == "tt9"
    assert TermKind.TMDB_KEYWORD not in values["Checked"]
    show = items["Show"]
    assert (
        values["Show"][TermKind.NETWORK],
        show.last_aired,
        values["Show"][TermKind.STREAMING],
    ) == (
        ["HBO"],
        date(2020, 5, 1),
        ["Netflix"],
    )


async def test_a_show_no_server_holds_has_its_seasons_from_tmdb(
    *,
    enrichment: TmdbEnrichment,
    database: Database,
) -> None:

    show = {"media_type": MediaType.SHOW, "tmdb_id": 4}
    chosen = "https://image.tmdb.org/t/p/original/chosen.jpg"
    async with database.write_session() as session:
        season = Season(media_item_id=1, season_num=1, title="Old title")
        seed_asset(season, ArtType.SEASON_POSTER, url=chosen)
        session.add_all(
            [
                MediaItem(id=1, title="Saved", **show),
                served_item(id=2, title="Served", server_item_id="show", **show),
            ]
        )
        await session.flush()
        session.add_all([season, Season(media_item_id=1, season_num=9, title="Kept")])
    job = JobProbe(JobKind.SYNC, database).job

    # It is read at every sync, and whichever libraries the sync covers.
    assert await enrichment.run(job) == 2
    assert await enrichment.run(job, library_ids=["1:1"]) == 1

    async with database.read_session() as session:
        repo = SeasonRepository(session)
        seasons = await repo.map_by_number_for_item(1)
        served = await repo.map_by_number_for_item(2)
    assert {number: season.title for number, season in seasons.items()} == {
        0: "Specials",
        1: "Season One",
        9: "Kept",
    }
    assert read_asset(seasons[1], ServerAsset.SEASON_POSTER).url == chosen
    # A server's own seasons are its sync's.
    assert served == {}


async def test_an_id_tmdb_fills_in_finds_the_titles_overturedb_entry(
    *, enrichment: TmdbEnrichment, database: Database
) -> None:
    async with database.write_session() as session:
        await enable_catalog(session)
        session.add(catalog_entry(imdb_id="tt0000001", no_theme=True))
        session.add(MediaItem(id=1, media_type=MediaType.MOVIE, title="A", tmdb_id=1))

    assert await enrichment.read_new([1]) == 1

    async with database.read_session() as session:
        item = await session.get_one(MediaItem, 1)
    assert read_asset(item, ServerAsset.THEME).needed is False


async def test_enrichment_reports_titles_tmdb_could_not_read(
    *,
    enrichment: TmdbEnrichment,
    tmdb: FakeTmdb,
    database: Database,
) -> None:

    async def down(_tmdb_id: int) -> TmdbFacts | None:
        raise OSError("TMDB is down")

    tmdb.answer = down
    async with database.write_session() as session:
        session.add(MediaItem(media_type=MediaType.MOVIE, title="A", tmdb_id=1))
    probe = JobProbe(JobKind.SYNC, database)
    assert await enrichment.run(probe.job) == 0

    [reason] = [
        entry["reason"]
        for _, payload in probe.events
        if (entry := payload.get("log"))
        and entry["target"] == "TMDB"
        and entry["outcome"] == JobOutcome.ERROR
    ]
    assert "could not read 1 of 1 titles" in reason
    assert "TMDB is down" in reason


async def test_enrichment_does_nothing_without_a_tmdb_key(
    *,
    app_config: Settings,
    enrichment: TmdbEnrichment,
    database: Database,
) -> None:
    app_config.TMDB_READ_ACCESS_TOKEN = SecretStr("")
    assert await enrichment.run(JobProbe(JobKind.SYNC, database).job) == 0


@pytest.mark.parametrize("library_ids", [None, ["1:2"]])
async def test_enrichment_reads_the_titles_in_the_sync_scope(
    library_ids: list[str] | None,
    monkeypatch: pytest.MonkeyPatch,
    *,
    enrichment: TmdbEnrichment,
    tmdb: FakeTmdb,
    database: Database,
) -> None:
    # One title at a time, and a line for every two.
    monkeypatch.setattr(tmdb_enrichment, "_CONCURRENCY", 1)
    monkeypatch.setattr(tmdb_enrichment, "_REPORT_EVERY", 2)
    tmdb.answer = _unknown
    async with database.write_session() as session:
        session.add_all(
            served_item(
                media_type=MediaType.MOVIE,
                title=f"Movie {n}",
                server_item_id=f"m{n}",
                library_id=f"1:{n}",
                tmdb_id=n,
            )
            for n in range(1, 4)
        )
    probe = JobProbe(JobKind.SYNC, database)
    await enrichment.run(probe.job, library_ids=library_ids)

    assert sorted(tmdb.asked) == ([2] if library_ids else [1, 2, 3])
    progress = [
        entry.reason
        for _, payload in probe.events
        if payload.get("log")
        and "reading details"
        in (entry := JobLogEntry.model_validate(payload["log"])).reason
    ]
    assert progress == (
        ["reading details 1-1 of 1"]
        if library_ids
        else ["reading details 1-2 of 3", "reading details 3-3 of 3"]
    )


async def test_new_titles_are_described_at_once_and_a_failure_is_only_logged(
    caplog: pytest.LogCaptureFixture,
    *,
    app_config: Settings,
    enrichment: TmdbEnrichment,
    tmdb: FakeTmdb,
    database: Database,
) -> None:
    """A title rematched while TMDB answers keeps none of the old title's facts."""

    async def answer(tmdb_id: int) -> TmdbFacts | None:
        if tmdb_id == 1:
            raise UpstreamError("TMDB is away")
        if tmdb_id == 2:
            async with database.write_session() as session:
                item = await session.get_one(MediaItem, 2)
                item.tmdb_id = 20
                session.add(item)
        return None

    tmdb.answer = answer
    async with database.write_session() as session:
        session.add_all(
            MediaItem(id=n, media_type=MediaType.MOVIE, title=str(n), tmdb_id=n)
            for n in range(1, 5)
        )
    app_config.TMDB_READ_ACCESS_TOKEN = SecretStr("")
    assert await enrichment.read_new([1]) == 0
    app_config.TMDB_READ_ACCESS_TOKEN = SecretStr("key")

    assert await enrichment.read_new([1, 2, 3]) == 1

    assert sorted(tmdb.asked) == [1, 2, 3]
    assert "could not read 1 of 3 titles" in caplog.text
    async with database.read_session() as session:
        assert (await session.get_one(MediaItem, 2)).tmdb_checked_id is None
