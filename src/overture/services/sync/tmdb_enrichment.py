"""Record what TMDB says about each title, for collection criteria and sets."""

lazy import asyncio
lazy import logging
lazy from collections.abc import Iterable
lazy from datetime import timedelta
lazy from itertools import batched

lazy from sqlmodel.ext.asyncio.session import AsyncSession

lazy from overture.config import Settings
lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.models.settings import get_app_settings
lazy from overture.db.session import Database
lazy from overture.db.stored import stored_id
lazy from overture.domain import JobOutcome, MediaType, TermKind
lazy from overture.integrations.tmdb import TMDBClient, TmdbFacts
lazy from overture.jobs.runner import ManagedJob
lazy from overture.repositories.copies import CopyRepository
lazy from overture.repositories.media_items import MediaItemRepository, TmdbTarget
lazy from overture.repositories.seasons import SeasonRepository
lazy from overture.repositories.terms import TermRepository
lazy from overture.services.needs import apply_needs
lazy from overture.utils.failures import Failure, attempt
lazy from overture.utils.security import sanitise_error
lazy from overture.utils.time import utc_now

logger = logging.getLogger(__name__)

#: How many titles' details are fetched from TMDB at once.
_CONCURRENCY = 4
#: How many titles each progress line of the run's log covers.
_REPORT_EVERY = 100
#: Ratings, streaming services and show status change, so facts are re-read.
REFRESH_AFTER = timedelta(days=7)


def describe_from_tmdb(
    item: MediaItem, facts: TmdbFacts | None
) -> dict[TermKind, Iterable[str]]:
    """Give a title its TMDB facts; return the values it holds with them, by kind.

    ``None`` clears them, for a title TMDB lacks.
    """
    show = facts if item.media_type is MediaType.SHOW else None
    item.original_language = facts.original_language if facts else None
    item.tmdb_rating = facts.rating if facts else None
    item.tmdb_votes = facts.votes if facts else None
    item.show_status = show.status if show else None
    item.last_aired = show.last_aired if show else None
    # Jellyfin names a movie's collection itself; keep that when TMDB is silent.
    if item.media_type is MediaType.MOVIE and (
        facts is None or facts.collection_id is not None
    ):
        item.tmdb_collection_id = facts.collection_id if facts else None
    # The media server's IDs win; TMDB fills those it does not name, which
    # lists, Radarr, Sonarr and OvertureDB match titles by.
    if facts is not None:
        item.imdb_id = item.imdb_id or facts.imdb_id
        item.tvdb_id = item.tvdb_id or facts.tvdb_id
    return {
        TermKind.ORIGIN_COUNTRY: facts.origin_countries if facts else (),
        TermKind.TMDB_KEYWORD: facts.keywords if facts else (),
        TermKind.COMPANY: facts.companies if facts else (),
        TermKind.STREAMING: facts.streaming if facts else (),
        TermKind.NETWORK: show.networks if show else (),
    }


async def _name_seasons(
    session: AsyncSession, item: MediaItem, facts: TmdbFacts | None
) -> None:
    """Give a show no server holds the seasons TMDB lists."""
    item_id = stored_id(item)
    if (
        facts
        and facts.season_titles
        and not await CopyRepository(session).of_item(item_id)
    ):
        await SeasonRepository(session).name_seasons(item_id, facts.season_titles)


class TmdbEnrichment:
    """Look up each title's TMDB facts once per TMDB ID, and again weekly.

    A show no server holds is looked up at every sync, as its seasons come
    from TMDB.
    """

    def __init__(
        self, *, app_config: Settings, database: Database, tmdb_client: TMDBClient
    ) -> None:
        self._config = app_config
        self._database = database
        self._tmdb = tmdb_client

    async def run(
        self, job: ManagedJob, *, library_ids: list[str] | None = None
    ) -> int:
        """Look up unchecked and outdated titles, reporting each bounded batch."""
        if not self._config.tmdb_configured:
            return 0
        async with self._database.read_session() as session:
            targets = await MediaItemRepository(session).titles_needing_tmdb_facts(
                utc_now() - REFRESH_AFTER, library_ids=library_ids
            )
        return await self._read(targets, job)

    async def read_new(self, item_ids: list[int]) -> int:
        """Look up titles a poll just added, so criteria can test them at once."""
        if not self._config.tmdb_configured or not item_ids:
            return 0
        async with self._database.read_session() as session:
            targets = await MediaItemRepository(session).titles_needing_tmdb_facts(
                utc_now() - REFRESH_AFTER, item_ids=item_ids
            )
        return await self._read(targets, None)

    async def _read(
        self,
        targets: list[TmdbTarget],
        job: ManagedJob | None,
    ) -> int:
        async with self._database.read_session() as session:
            region = (await get_app_settings(session)).tmdb_region
        checked = 0
        failures: list[str] = []
        for index, chunk in enumerate(batched(targets, _CONCURRENCY, strict=False)):
            if job is not None:
                start = index * _CONCURRENCY
                if start % _REPORT_EVERY < _CONCURRENCY:
                    await job.report(
                        JobOutcome.STARTED,
                        "TMDB",
                        f"reading details {start + 1}"
                        f"-{min(start + _REPORT_EVERY, len(targets))} "
                        f"of {len(targets)}",
                        finished=False,
                    )
            results = await asyncio.gather(
                *(
                    attempt(
                        f"Reading the details of TMDB {target.tmdb_id}",
                        self._tmdb.get_facts(target.media_type, target.tmdb_id, region),
                    )
                    for target in chunk
                )
            )
            now = utc_now()
            described: list[MediaItem] = []
            async with self._database.write_session() as session:
                for target, result in zip(chunk, results, strict=True):
                    if isinstance(result, Failure):
                        failures.append(sanitise_error(result.reason))
                        continue
                    item = await session.get(MediaItem, target.item_id)
                    # The title may have been rematched while TMDB answered.
                    if item is None or item.tmdb_id != target.tmdb_id:
                        continue
                    await TermRepository(session).assign(
                        target.item_id, describe_from_tmdb(item, result)
                    )
                    await _name_seasons(session, item, result)
                    item.tmdb_checked_id = target.tmdb_id
                    item.tmdb_checked_at = now
                    session.add(item)
                    described.append(item)
                # An ID TMDB filled in can name the title's OvertureDB entry.
                await apply_needs(session, items=described)
            checked += len(described)
        if failures:
            # Unread titles keep no facts, so criteria cannot match them yet.
            message = (
                f"could not read {len(failures)} of {len(targets)} titles, which "
                f"the next sync tries again: {failures[0]}"
            )
            if job is None:
                logger.warning("TMDB %s", message)
            else:
                await job.report(JobOutcome.ERROR, "TMDB", message, finished=False)
        return checked
