"""Full sync refreshes saved, unconnected TMDB shows without losing selections."""

lazy from collections.abc import AsyncIterator, Sequence
lazy from pathlib import Path
lazy from typing import override

lazy import httpx2
lazy import pytest
lazy from pydantic import SecretStr

lazy from overture.config import Settings
lazy from overture.db.ledger import read_asset
lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.models.media_item_copy import MediaItemCopy
lazy from overture.db.models.season import Season
lazy from overture.db.session import Database
lazy from overture.domain import ArtType, JobKind, MediaType, ServerAsset, ServerType
lazy from overture.integrations.tmdb import TMDBClient, TmdbDetails, TmdbSeason
lazy from overture.jobs.lifecycle import ManagedJobLifecycle
lazy from overture.jobs.runner import run_managed_job
lazy from overture.jobs.tally import JobTally
lazy from overture.media_servers.adapters import ServerItem, ServerSection
lazy from overture.repositories.seasons import SeasonRepository
lazy from overture.schemas.job_log import JobLogEntry
lazy from overture.services.sync.reconciler import LibraryReconciler, SyncResult
lazy from overture.services.sync.runner import run_sync
lazy from overture.services.sync.tmdb_seasons import TmdbSeasonSync
lazy from overture.utils.time import utc_now
lazy from tests.helpers.factories import seed_asset
lazy from tests.helpers.media_servers import TEST_SERVER_ID, served_item
lazy from tests.helpers.publishers import NullEventPublisher
lazy from tests.helpers.runtime_helpers import (
    JobProbe,
    NoopProviderRegistry,
    NoTmdbFacts,
)
lazy from tests.helpers.sync_helpers import (
    NoCollections,
    NoGroups,
)

LIFECYCLE = ManagedJobLifecycle(JobKind.SYNC)


class TmdbStub(TMDBClient):
    def __init__(self, *, fail_first: bool = False) -> None:
        self.calls: list[int] = []
        self.fail_first = fail_first

    @override
    async def get_details(
        self, media_type: MediaType, tmdb_id: int
    ) -> TmdbDetails | None:
        assert media_type == MediaType.SHOW
        self.calls.append(tmdb_id)
        if self.fail_first and tmdb_id == 1:
            raise httpx2.ConnectError("TMDB unavailable")
        return TmdbDetails(
            media_type=MediaType.SHOW,
            tmdb_id=tmdb_id,
            title="Show",
            year=2026,
            tvdb_id=None,
            imdb_id=None,
            poster_url=None,
            background_url=None,
            seasons=(
                TmdbSeason(0, "Specials", 1, None),
                TmdbSeason(1, "Season One", 10, None),
                TmdbSeason(2, "Season Two", 10, None),
                TmdbSeason(3, "Announced", 0, None),
            ),
        )


@pytest.mark.parametrize("fail_first", [False, True])
async def test_full_sync_without_server_refreshes_only_unconnected_shows(
    tmp_path: Path, app_config: Settings, database: Database, fail_first: bool
) -> None:
    app_config.TMDB_READ_ACCESS_TOKEN = SecretStr("tmdb-test")
    client = TmdbStub(fail_first=fail_first)
    service = TmdbSeasonSync(
        app_config=app_config,
        database=database,
        tmdb_client=client,
        publisher=NullEventPublisher(),
    )
    async with database.write_session() as session:
        session.add_all(
            [
                MediaItem(id=1, title="First", media_type=MediaType.SHOW, tmdb_id=1),
                MediaItem(id=2, title="Second", media_type=MediaType.SHOW, tmdb_id=2),
                served_item(
                    id=3,
                    title="Connected",
                    media_type=MediaType.SHOW,
                    tmdb_id=3,
                    server_item_id="server-show",
                ),
                MediaItem(id=4, title="Movie", media_type=MediaType.MOVIE, tmdb_id=4),
                MediaItem(
                    id=5,
                    title="Removed",
                    media_type=MediaType.SHOW,
                    tmdb_id=5,
                    server_removed_at=utc_now(),
                ),
            ]
        )
        await session.flush()
        session.add_all(
            [
                Season(id=1, media_item_id=2, season_num=1, title="Old title"),
                Season(id=2, media_item_id=2, season_num=9, title="Retained season"),
            ]
        )
        await session.flush()
        season = await session.get(Season, 1)
        assert season is not None
        seed_asset(
            season,
            ArtType.SEASON_POSTER,
            url="https://image.tmdb.org/t/p/original/chosen.jpg",
        )
        session.add(season)

    class EmptyServer:
        server_type = ServerType.PLEX

        async def get_sections(self) -> list[ServerSection]:
            return []

        async def iter_items(self, **_: object) -> AsyncIterator[list[ServerItem]]:
            for page in ():
                yield page

    class NothingToReconcile(LibraryReconciler):
        def __init__(self) -> None:
            pass

        @override
        async def record_libraries(
            self, server_id: int, sections: Sequence[ServerSection]
        ) -> None:
            """Record nothing; the test reconciles no database."""

        @override
        async def sync_staged(self, *_args: object, **_kwargs: object) -> SyncResult:
            return SyncResult()

    for run in range(2):
        probe = JobProbe(lifecycle=LIFECYCLE)
        await run_sync(
            probe.context,
            provider_registry=NoopProviderRegistry(EmptyServer()),
            reconciler=NothingToReconcile(),
            config_dir=tmp_path,
            tmdb_seasons=service,
            enrichment=NoTmdbFacts(),
            collections=NoCollections(),
            groups=NoGroups(),
        )
        result = probe.terminal().payload.model_dump(mode="json")
        assert result["total"] == result["done"] == 2
        assert result["log_targets"].get("Error", 0) == int(fail_first)
        assert result["log_targets"].get("Updated", 0) == (
            0 if run else 2 - int(fail_first)
        )
        assert result["log_targets"].get("Unchanged", 0) == (
            2 - int(fail_first) if run else 0
        )
    # Shows are fetched concurrently, each once per run.
    assert sorted(client.calls) == [1, 1, 2, 2]
    async with database.read_session() as session:
        seasons = await SeasonRepository(session).map_by_number_for_item(2)
        assert set(seasons) == {0, 1, 2, 9}
        assert seasons[1].title == "Season One"
        assert read_asset(seasons[1], ServerAsset.SEASON_POSTER).url == (
            "https://image.tmdb.org/t/p/original/chosen.jpg"
        )
        assert all(season.episode_count == 0 for season in seasons.values())


async def test_unconfigured_tmdb_and_show_linked_after_planning_are_skipped(
    app_config: Settings, database: Database
) -> None:
    client = TmdbStub()
    service = TmdbSeasonSync(
        app_config=app_config,
        database=database,
        tmdb_client=client,
        publisher=NullEventPublisher(),
    )
    async with database.write_session() as session:
        session.add(MediaItem(id=1, title="Show", media_type=MediaType.SHOW, tmdb_id=1))
    app_config.TMDB_READ_ACCESS_TOKEN = SecretStr("")
    assert await service.targets() == []
    app_config.TMDB_READ_ACCESS_TOKEN = SecretStr("tmdb-test")
    [expected] = await service.targets()
    async with database.write_session() as session:
        current = await session.get(MediaItem, 1)
        assert current is not None
        # A sync finds the show on the server after the run planned it.
        session.add(
            MediaItemCopy(
                media_item_id=1,
                server_id=TEST_SERVER_ID,
                media_type=MediaType.SHOW,
                server_item_id="now-connected",
                library_id="1:1",
            )
        )
    probe = JobProbe(lifecycle=LIFECYCLE)
    async with run_managed_job(probe.context, JobTally()) as job:
        await job.started()
        await job.planned(1)
        await service.run([expected], job)
    assert probe.terminal().payload.model_dump(mode="json")["done"] == 1
    assert (
        JobLogEntry.model_validate(probe.events[-2][1]["log"])
        .format()
        .startswith("Skipped Show - ")
    )
    assert client.calls == []


async def test_a_show_tmdb_lost_or_changed_while_read_keeps_its_seasons(
    app_config: Settings, database: Database
) -> None:
    class Changing(TmdbStub):
        @override
        async def get_details(
            self, media_type: MediaType, tmdb_id: int
        ) -> TmdbDetails | None:
            if tmdb_id == 1:
                return None
            async with database.write_session() as session:
                show = await session.get_one(MediaItem, tmdb_id)
                show.tmdb_id = 99
                session.add(show)
            return await super().get_details(media_type, tmdb_id)

    app_config.TMDB_READ_ACCESS_TOKEN = SecretStr("tmdb-test")
    service = TmdbSeasonSync(
        app_config=app_config,
        database=database,
        tmdb_client=Changing(),
        publisher=NullEventPublisher(),
    )
    async with database.write_session() as session:
        session.add_all(
            [
                MediaItem(id=n, title=str(n), media_type=MediaType.SHOW, tmdb_id=n)
                for n in (1, 2)
            ]
        )
    probe = JobProbe(lifecycle=LIFECYCLE)
    async with run_managed_job(probe.context, JobTally()) as job:
        await service.run(await service.targets(), job)
        probe.request_stop()
        await service.run(await service.targets(), job)

    lines = sorted(
        JobLogEntry.model_validate(payload["log"]).format()
        for _, payload in probe.events
        if payload.get("log")
    )
    assert lines == [
        "Error 1 - Show was not found on TMDB",
        "Skipped 2 - show changed while reading TMDB",
    ]
    async with database.read_session() as session:
        for number in (1, 2):
            assert not await SeasonRepository(session).map_by_number_for_item(number)
