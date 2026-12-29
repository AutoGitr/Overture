"""Saved schedule query helpers."""

lazy from collections.abc import Sequence

lazy from sqlmodel import col, select
lazy from sqlmodel.ext.asyncio.session import AsyncSession

lazy from overture.db.models.saved_schedule import SavedSchedule
lazy from overture.domain import ScheduleKind

#: The schedules people name and save, which only runs of these kinds have.
_NAMED = select(SavedSchedule).where(
    col(SavedSchedule.kind).in_((ScheduleKind.ASSETS, ScheduleKind.SYNC))
)


class SavedScheduleRepository:
    """Centralize persisted schedule queries and mutations."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def singleton(self, kind: ScheduleKind) -> SavedSchedule | None:
        """Return the singleton schedule row for *kind*, if one was saved."""
        return (
            await self.session.exec(
                select(SavedSchedule).where(col(SavedSchedule.kind) == kind)
            )
        ).first()

    async def named(self) -> Sequence[SavedSchedule]:
        """Return the schedules people save, oldest first."""
        stmt = _NAMED.order_by(col(SavedSchedule.created_at), col(SavedSchedule.id))
        return (await self.session.exec(stmt)).all()

    async def move_library(self, library_id: str, replacement: str) -> None:
        """Make every schedule that names a library name its replacement instead."""
        await self._replace("library_ids", library_id, replacement)

    async def rename_group(self, name: str, replacement: str) -> None:
        """Make every schedule that runs a collection group name it as renamed."""
        await self._replace("collection_groups", name, replacement)

    async def _replace(self, key: str, value: str, replacement: str) -> None:
        """Replace *value* in each named schedule's list under *key*."""
        for record in await self.named():
            values: list[str] = record.payload.get(key) or []
            if value in values:
                moved = [replacement if each == value else each for each in values]
                record.payload = {**record.payload, key: list(dict.fromkeys(moved))}
                self.session.add(record)
