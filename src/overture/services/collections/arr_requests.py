"""Missing titles of a collection's lists, and requesting them from Radarr or Sonarr."""

lazy from overture.db.models.media_collection import CollectionLibrary, MediaCollection
lazy from overture.db.models.settings import AppSettings, get_app_settings
lazy from overture.domain import MediaType
lazy from overture.schemas.collections import (
    ArrTagRead,
    CollectionArrOptions,
    CollectionMissing,
    CollectionMissingTitle,
    CollectionRequest,
    CollectionRequestResult,
)
lazy from overture.services.collections.access import CollectionAccess
lazy from overture.services.collections.member_effects import MemberEffects
lazy from overture.services.collections.rules import criteria_of
lazy from overture.services.collections.sources import SourceResolver
lazy from overture.utils.errors import OvertureError, UpstreamError


class CollectionArr:
    """Radarr and Sonarr as collections use them: tags, options and requests."""

    def __init__(
        self,
        *,
        access: CollectionAccess,
        sources: SourceResolver,
        effects: MemberEffects,
    ) -> None:
        self._access = access
        self._sources = sources
        self._effects = effects

    async def tags(self, media_type: MediaType) -> list[ArrTagRead]:
        """Return the tags configured in Radarr for movies, in Sonarr for shows."""
        return await self._sources.arr(media_type).list_tags()

    async def options(self, media_type: MediaType) -> CollectionArrOptions:
        """The quality profiles Radarr or Sonarr offers."""
        return CollectionArrOptions(
            quality_profiles=await self._sources.arr(media_type).quality_profiles()
        )

    def _lists(self, row: MediaCollection) -> list[CollectionLibrary]:
        """The libraries the collection selects from, on the configured servers."""
        return [
            part
            for part in row.libraries
            if part.criteria is not None
            and self._access.provider_registry.configured_server_id(part.server_id)
        ]

    async def missing(self, collection_id: int) -> CollectionMissing:
        """Titles the collection's lists hold that its libraries lack.

        Each title is named from TMDB, so none are listed without a TMDB token.
        """
        async with self._access.database.read_session() as session:
            row = await self._access.require(session, collection_id)
        requestable = any(
            self._sources.arr(media_type).configured for media_type in row.media_types
        )
        if row.rule is None or not self._access.app_config.tmdb_configured:
            return CollectionMissing(titles=[], requestable=requestable)
        found: dict[tuple[MediaType, int], CollectionMissingTitle] = {}
        truncated = False
        region = await self._access.libraries.region()
        for part in self._lists(row):
            missing = await self._effects.missing(
                criteria_of(part),
                part.media_type,
                await self._access.libraries.part_items(part),
                region=region,
            )
            truncated = truncated or missing.truncated
            for title in missing.titles:
                found.setdefault((title.media_type, title.tmdb_id), title)
        return CollectionMissing(
            titles=list(found.values()), truncated=truncated, requestable=requestable
        )

    async def request_missing(
        self, collection_id: int, body: CollectionRequest
    ) -> CollectionRequestResult:
        """Ask Radarr or Sonarr for missing titles, or for the chosen ones.

        A library whose titles cannot be requested leaves the others to go on.

        Raises:
            OvertureError: When nothing could be requested and something failed.
        """
        async with self._access.database.read_session() as session:
            row = await self._access.require(session, collection_id)
            settings = await get_app_settings(session)
        chosen = {
            media_type: [
                t.tmdb_id for t in body.titles or () if t.media_type is media_type
            ]
            for media_type in row.media_types
        }
        failure: OvertureError | None = None
        result = CollectionRequestResult()
        for part in self._lists(row):
            tmdb_ids: list[int] | None = None
            if body.titles is not None:
                # A title is requested once, however many libraries could hold it.
                tmdb_ids = chosen.pop(part.media_type, None)
                if not tmdb_ids:
                    continue
            elif not self._sources.arr(part.media_type).configured:
                continue
            try:
                done = await self._request(part, tmdb_ids, settings)
            except OvertureError as exc:
                failure = failure or exc
                result.errors.append(str(exc))
                continue
            result.requested += done.requested
            result.present += done.present
            result.errors += done.errors
        if result.errors and not result.requested:
            raise failure or UpstreamError("; ".join(result.errors[:3]))
        return result

    async def _request(
        self, part: CollectionLibrary, tmdb_ids: list[int] | None, settings: AppSettings
    ) -> CollectionRequestResult:
        """Request the given titles, or every missing one, for one library."""
        media_type = part.media_type
        items = await self._access.libraries.part_items(part)
        if tmdb_ids is None:
            tmdb_ids = await self._effects.missing_ids(
                criteria_of(part), media_type, items, region=settings.tmdb_region
            )
        return await self._effects.request(media_type, tmdb_ids, items, settings)
