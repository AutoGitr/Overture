"""Custom library filters saved under a name."""

lazy from sqlmodel import col, func, select
lazy from sqlmodel.ext.asyncio.session import AsyncSession

lazy from overture.db.models.saved_filter import SavedFilter
lazy from overture.db.stored import stored_id
lazy from overture.domain import MediaType
lazy from overture.schemas.common import Status, StatusResponse
lazy from overture.schemas.criteria import FilterGroup
lazy from overture.schemas.library_filters import SavedFilterRead, SavedFilterWrite
lazy from overture.services.collections.access import CollectionAccess
lazy from overture.services.collections.validation import CollectionValidator
lazy from overture.utils.errors import (
    ConflictError,
    InvalidRequestError,
    NotFoundError,
    OvertureError,
)
lazy from overture.utils.time import utc_now

_NOT_FOUND = "Saved filter not found"


def _named_type(body: SavedFilterWrite) -> MediaType | None:
    """The media type the filter's TMDB IDs name, if it names titles by ID."""
    return body.media_type if body.criteria.names_titles() else None


class SavedFilters:
    """Keep custom filters by name, each offered where its conditions apply."""

    def __init__(
        self, *, access: CollectionAccess, validator: CollectionValidator
    ) -> None:
        self._access = access
        self._validator = validator

    async def read_all(self) -> list[SavedFilterRead]:
        """Every saved filter by name, with the media types it applies to."""
        async with self._access.database.read_session() as session:
            rows = await session.exec(
                select(SavedFilter).order_by(col(SavedFilter.name), col(SavedFilter.id))
            )
            return [self._read(row) for row in rows]

    async def create(self, body: SavedFilterWrite) -> SavedFilterRead:
        """Save a custom filter.

        Raises:
            ConflictError: When a filter has the name.
            InvalidRequestError: When no media type's titles can be tested
                by all its conditions.
        """
        self._require_applicable(body)
        now = utc_now()
        async with self._access.database.write_session() as session:
            await self._require_free_name(session, body.name)
            row = SavedFilter(
                name=body.name,
                media_type=_named_type(body),
                criteria=body.criteria.model_dump(mode="json"),
                created_at=now,
                updated_at=now,
            )
            session.add(row)
            await session.flush()
            return self._read(row)

    async def update(self, filter_id: int, body: SavedFilterWrite) -> SavedFilterRead:
        """Rename a saved filter or change its criteria.

        Raises:
            NotFoundError: When there is no such filter.
            ConflictError: As :meth:`create` raises it.
            InvalidRequestError: As :meth:`create` raises it.
        """
        self._require_applicable(body)
        async with self._access.database.write_session() as session:
            row = await session.get(SavedFilter, filter_id)
            if row is None:
                raise NotFoundError(_NOT_FOUND)
            await self._require_free_name(session, body.name, but=filter_id)
            row.name = body.name
            row.media_type = _named_type(body)
            row.criteria = body.criteria.model_dump(mode="json")
            row.updated_at = utc_now()
            session.add(row)
            return self._read(row)

    async def delete(self, filter_id: int) -> StatusResponse:
        """Forget a saved filter.

        Raises:
            NotFoundError: When there is no such filter.
        """
        async with self._access.database.write_session() as session:
            row = await session.get(SavedFilter, filter_id)
            if row is None:
                raise NotFoundError(_NOT_FOUND)
            await session.delete(row)
        return StatusResponse(status=Status.OK)

    def _unavailable(
        self, criteria: FilterGroup, named: MediaType | None
    ) -> dict[MediaType, str]:
        """Why each media type's titles cannot be tested by the criteria."""
        servers = self._access.servers.configured_types()
        unavailable: dict[MediaType, str] = {}
        for media_type in MediaType:
            if named is not None and named is not media_type:
                unavailable[media_type] = f"Its TMDB IDs name {named.plural}"
                continue
            try:
                self._validator.library_criteria(media_type, criteria, servers)
            except OvertureError as error:
                unavailable[media_type] = str(error)
        return unavailable

    def _require_applicable(self, body: SavedFilterWrite) -> None:
        unavailable = self._unavailable(body.criteria, _named_type(body))
        if len(unavailable) == len(MediaType):
            raise InvalidRequestError("; ".join(unavailable.values()))

    def _read(self, row: SavedFilter) -> SavedFilterRead:
        criteria = FilterGroup.model_validate(row.criteria)
        unavailable = self._unavailable(criteria, row.media_type)
        return SavedFilterRead(
            id=stored_id(row),
            name=row.name,
            criteria=criteria,
            media_type=row.media_type,
            media_types=[
                media_type for media_type in MediaType if media_type not in unavailable
            ],
            unavailable=unavailable,
        )

    @staticmethod
    async def _require_free_name(
        session: AsyncSession, name: str, *, but: int | None = None
    ) -> None:
        """Refuse a name another filter than *but* has, ignoring case."""
        named = select(SavedFilter.id).where(
            func.casefold(SavedFilter.name) == name.casefold(),
            col(SavedFilter.id) != but,
        )
        if (await session.exec(named)).first() is not None:
            raise ConflictError(f"A saved filter is already named {name}")
