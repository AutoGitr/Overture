"""Refresh seasons for saved TMDB shows that have no media-server item."""

lazy import asyncio
lazy import logging

lazy from sqlmodel.ext.asyncio.session import AsyncSession

lazy from overture.config import Settings
lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.models.season import Season
lazy from overture.db.session import Database
lazy from overture.db.stored import stored_id
lazy from overture.domain import JobOutcome, MediaType
lazy from overture.integrations.tmdb import TMDBClient
lazy from overture.jobs.runner import ManagedJob
lazy from overture.jobs.tally import JobTally
lazy from overture.repositories.copies import CopyRepository
lazy from overture.repositories.media_items import MediaItemRepository
lazy from overture.repositories.seasons import SeasonRepository
lazy from overture.services.items.library import emit_library_item_upserted
lazy from overture.utils.errors import NotFoundError
lazy from overture.utils.failures import Failure, attempt
lazy from overture.utils.time import utc_now
lazy from overture.ws.events import EventPublisher

logger = logging.getLogger(__name__)

#: How many shows' seasons are fetched from TMDB at once.
_CONCURRENCY = 4


class TmdbSeasonSync:
    """Add newly listed seasons without replacing saved asset selections."""

    def __init__(
        self,
        *,
        app_config: Settings,
        database: Database,
        tmdb_client: TMDBClient,
        publisher: EventPublisher,
    ) -> None:
        self._config = app_config
        self._database = database
        self._tmdb = tmdb_client
        self._publisher = publisher

    async def targets(self) -> list[MediaItem]:
        """Plan only visible, unconnected shows while TMDB is configured."""
        if not self._config.tmdb_configured:
            return []
        async with self._database.read_session() as session:
            return await MediaItemRepository(session).list_unconnected_tmdb_shows()

    async def run(self, items: list[MediaItem], job: ManagedJob[JobTally]) -> None:
        """Refresh one show per transaction and report each planned outcome.

        A few shows are fetched at once; TMDB's own rate limit paces them.
        """
        pending = iter(items)

        async def refresh_pending() -> None:
            for item in pending:
                if job.stop_requested():
                    return
                refreshed = await attempt(
                    f"Reading the TMDB seasons of {item.title}", self._refresh(item)
                )
                outcome, reason = (
                    (JobOutcome.ERROR, refreshed.reason)
                    if isinstance(refreshed, Failure)
                    else refreshed
                )
                await job.report(outcome, item.title, reason)

        async with asyncio.TaskGroup() as group:
            for _ in range(min(_CONCURRENCY, len(items))):
                group.create_task(refresh_pending())

    async def _refresh(self, expected: MediaItem) -> tuple[JobOutcome, str]:
        """Fetch outside the write session, then recheck that the show is unlinked."""
        if expected.tmdb_id is None:
            raise ValueError("TMDB season sync requires a show with a TMDB ID")
        item_id = stored_id(expected)
        async with self._database.read_session() as session:
            current = await session.get(MediaItem, item_id)
            if not await self._unconnected(session, current, expected):
                return JobOutcome.SKIPPED, "show is no longer an unconnected TMDB item"
        details = await self._tmdb.get_details(MediaType.SHOW, expected.tmdb_id)
        if details is None:
            raise NotFoundError("Show was not found on TMDB")
        changed = False
        async with self._database.write_session() as session:
            current = await session.get(MediaItem, expected.id)
            if current is None or not await self._unconnected(
                session, current, expected
            ):
                return JobOutcome.SKIPPED, "show changed while reading TMDB"
            seasons = await SeasonRepository(session).map_by_number_for_item(item_id)
            for incoming in details.tracked_seasons:
                season = seasons.get(incoming.season_num)
                if season is None:
                    session.add(
                        Season(
                            media_item_id=expected.id,
                            season_num=incoming.season_num,
                            title=incoming.title,
                        )
                    )
                    changed = True
                elif season.title != incoming.title:
                    season.title = incoming.title
                    session.add(season)
                    changed = True
            current.last_synced_at = utc_now()
            session.add(current)
        if changed:
            await emit_library_item_upserted(
                item_id, "sync", self._publisher, database=self._database
            )
            return JobOutcome.UPDATED, "seasons refreshed from TMDB"
        return JobOutcome.UNCHANGED, "seasons match TMDB"

    @staticmethod
    async def _unconnected(
        session: AsyncSession, current: MediaItem | None, expected: MediaItem
    ) -> bool:
        """Whether *current* is still the planned show and no server holds it."""
        return (
            current is not None
            and current.media_type == MediaType.SHOW
            and current.tmdb_id == expected.tmdb_id
            and current.server_removed_at is None
            and not await CopyRepository(session).of_item(stored_id(expected))
        )
