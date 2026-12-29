"""The media server's libraries, as syncs record them."""

lazy from collections.abc import Collection, Sequence
lazy from datetime import datetime
lazy from typing import Protocol

lazy from sqlmodel import col, func, select
lazy from sqlmodel.ext.asyncio.session import AsyncSession

lazy from overture.db.models.library import Library
lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.models.media_item_copy import MediaItemCopy
lazy from overture.domain import MediaSortKey, MediaType, media_sort_key
lazy from overture.repositories.copies import not_removed


def listing_order(
    library: Library, server_ids: Sequence[int]
) -> tuple[MediaSortKey, int, MediaSortKey]:
    """Where a library is listed: movies first, then by server, then by title.

    *server_ids* gives the configured servers in MEDIA_SERVERS order.
    """
    server_id = library.server_id
    return (
        media_sort_key(library.media_type, "", ""),
        server_ids.index(server_id) if server_id in server_ids else len(server_ids),
        media_sort_key(library.media_type, library.title, library.id),
    )


class ListedLibrary(Protocol):
    """What a sync records of each library a server lists."""

    @property
    def library_id(self) -> str:
        """The server's ID for the library."""
        ...

    @property
    def title(self) -> str:
        """The library's title."""
        ...

    @property
    def media_type(self) -> MediaType:
        """Whether the library holds movies or shows."""
        ...


class LibraryRepository:
    """Record and read the servers' libraries."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def record(
        self, server_id: int, sections: Sequence[ListedLibrary], now: datetime
    ) -> None:
        """Store the libraries a server lists; mark its others removed at *now*."""
        listed = {
            (section.library_id, section.media_type): section for section in sections
        }
        known = (
            await self.session.exec(
                select(Library).where(col(Library.server_id) == server_id)
            )
        ).all()
        for library in known:
            if (library.id, library.media_type) not in listed:
                library.removed_at = library.removed_at or now
                self.session.add(library)
        # A key listed with the other type is marked removed before it is
        # listed again, since the server lists each key once.
        await self.session.flush()
        for library in known:
            section = listed.pop((library.id, library.media_type), None)
            if section is not None:
                library.title = section.title
                library.removed_at = None
                self.session.add(library)
        await self.session.flush()
        self.session.add_all(
            Library(
                id=section.library_id,
                server_id=server_id,
                title=section.title,
                media_type=section.media_type,
            )
            for section in listed.values()
        )

    async def listed(self, ids: Collection[str] | None = None) -> list[Library]:
        """Return the libraries servers list, all or those of *ids*."""
        stmt = select(Library).where(col(Library.removed_at).is_(None))
        if ids is not None:
            stmt = stmt.where(col(Library.id).in_(ids))
        return list((await self.session.exec(stmt)).all())

    async def counts(self, media_type: MediaType | None) -> list[tuple[Library, int]]:
        """Return the listed libraries with how many visible items each holds."""
        visible = (
            select(func.count())
            .select_from(MediaItemCopy)
            .join(MediaItem, col(MediaItem.id) == col(MediaItemCopy.media_item_id))
            .where(
                col(MediaItemCopy.library_id) == col(Library.id),
                col(MediaItemCopy.media_type) == col(Library.media_type),
                col(MediaItemCopy.removed_at).is_(None),
                not_removed(),
            )
            .scalar_subquery()
        )
        stmt = select(Library, visible).where(col(Library.removed_at).is_(None))
        if media_type is not None:
            stmt = stmt.where(col(Library.media_type) == media_type)
        return [(library, count) for library, count in (await self.session.exec(stmt))]
