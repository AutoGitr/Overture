"""Media-server collection query helpers."""

lazy from collections.abc import Collection, Iterable, Sequence

lazy from sqlalchemy import ColumnElement
lazy from sqlmodel import col, delete, or_, select
lazy from sqlmodel.ext.asyncio.session import AsyncSession

lazy from overture.db.models.collection_group import CollectionGroup
lazy from overture.db.models.collection_rule import CollectionRule
lazy from overture.db.models.media_collection import (
    CollectionCopy,
    CollectionLibrary,
    MediaCollection,
    MediaCollectionMember,
)
lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.models.media_server import MediaServer
lazy from overture.db.session import CHUNK_SIZE, id_in
lazy from overture.domain import MediaType, library_server
lazy from overture.repositories.copies import in_libraries


def _unmanaged(collection_id: int | None) -> ColumnElement[bool]:
    """Whether the collection the column names is one Overture does not manage."""
    return col(collection_id).not_in(select(CollectionRule.collection_id))


class CollectionRepository:
    """Centralize media-server collection persistence operations."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def groups(self) -> list[CollectionGroup]:
        """Return every group."""
        return list((await self.session.exec(select(CollectionGroup))).all())

    async def group(self, name: str | None) -> CollectionGroup | None:
        """Return the group named *name*; none for no name."""
        if not name:
            return None
        return (
            await self.session.exec(
                select(CollectionGroup).where(col(CollectionGroup.name) == name)
            )
        ).first()

    async def ensure_group(self, name: str) -> CollectionGroup:
        """Return the group named *name*, added without defaults if new."""
        group = await self.group(name)
        if group is None:
            group = CollectionGroup(name=name)
            self.session.add(group)
            await self.session.flush()
        return group

    async def get(self, collection_id: int) -> MediaCollection | None:
        """Return a collection row."""
        return (
            await self.session.exec(
                select(MediaCollection).where(col(MediaCollection.id) == collection_id)
            )
        ).first()

    async def group_members(self, group: CollectionGroup) -> list[MediaCollection]:
        """Return the collections of a group."""
        return list(
            (
                await self.session.exec(
                    select(MediaCollection)
                    .where(col(MediaCollection.group_id) == group.id)
                    .order_by(col(MediaCollection.id))
                )
            ).all()
        )

    async def find_server(
        self, server_id: int, server_item_id: str
    ) -> MediaCollection | None:
        """Return the collection one of whose server copies this is."""
        return (
            await self.session.exec(
                select(MediaCollection)
                .join(
                    CollectionCopy,
                    col(CollectionCopy.collection_id) == col(MediaCollection.id),
                )
                .where(
                    col(CollectionCopy.server_id) == server_id,
                    col(CollectionCopy.server_item_id) == server_item_id,
                )
            )
        ).first()

    async def list_managed_franchise(
        self, tmdb_collection_id: int
    ) -> list[MediaCollection]:
        """Return the managed collections of a TMDB collection."""
        return list(
            (
                await self.session.exec(
                    select(MediaCollection)
                    .where(
                        col(MediaCollection.tmdb_collection_id) == tmdb_collection_id,
                        col(MediaCollection.id).in_(
                            select(CollectionRule.collection_id)
                        ),
                    )
                    .order_by(col(MediaCollection.id))
                )
            ).all()
        )

    async def list_all(self) -> list[MediaCollection]:
        """Return every collection."""
        return list((await self.session.exec(select(MediaCollection))).all())

    async def run_targets(
        self,
        *,
        after: int = 0,
        collection_ids: list[int] | None,
        collection_groups: list[str] | None = None,
        include_unmonitored: bool,
        limit: int = CHUNK_SIZE,
    ) -> list[MediaCollection]:
        """Return a bounded page of managed collections in the scope.

        The scope is *collection_ids* and the collections of
        *collection_groups*, or every collection when neither is given. Asset
        runs leave collections Overture does not manage as they are.
        """
        stmt = select(MediaCollection).where(
            col(MediaCollection.id) > after,
            col(MediaCollection.id).in_(select(CollectionRule.collection_id)),
        )
        chosen: list[ColumnElement[bool]] = []
        if collection_ids is not None:
            chosen.append(col(MediaCollection.id).in_(collection_ids))
        if collection_groups is not None:
            chosen.append(
                col(MediaCollection.group_id).in_(
                    select(CollectionGroup.id).where(
                        col(CollectionGroup.name).in_(collection_groups)
                    )
                )
            )
        if chosen:
            stmt = stmt.where(or_(*chosen))
        if not include_unmonitored:
            stmt = stmt.where(col(MediaCollection.monitored).is_(True))
        return list(
            (
                await self.session.exec(
                    stmt.order_by(col(MediaCollection.id)).limit(limit)
                )
            ).all()
        )

    async def collection_ids_by_item(
        self, item_ids: Collection[int]
    ) -> dict[int, list[int]]:
        """Link movies to a collection matching their TMDB franchise."""
        found: dict[int, list[int]] = {}
        stmt = (
            select(
                col(MediaCollectionMember.media_item_id),
                col(MediaCollectionMember.collection_id),
            )
            .join(
                MediaCollection,
                col(MediaCollection.id) == col(MediaCollectionMember.collection_id),
            )
            .join(
                MediaItem,
                col(MediaItem.id) == col(MediaCollectionMember.media_item_id),
            )
            .where(
                id_in(MediaCollectionMember.media_item_id, item_ids),
                col(MediaCollection.tmdb_collection_id)
                == col(MediaItem.tmdb_collection_id),
            )
            .order_by(col(MediaCollection.id))
        )
        for item_id, collection_id in await self.session.exec(stmt):
            found.setdefault(item_id, []).append(collection_id)
        return found

    async def replace_members(
        self, collection_id: int, media_item_ids: Collection[int]
    ) -> None:
        """Make *media_item_ids* the collection's members."""
        await self.session.exec(
            delete(MediaCollectionMember).where(
                col(MediaCollectionMember.collection_id) == collection_id
            )
        )
        self.session.add_all(
            MediaCollectionMember(
                collection_id=collection_id, media_item_id=item_id, position=position
            )
            for position, item_id in enumerate(media_item_ids)
        )

    async def forget_copies(
        self, collection_id: int, copy_ids: Collection[int]
    ) -> MediaCollection:
        """Record that servers no longer hold these copies of a collection.

        It keeps the members of the copies that remain, and those chosen by
        hand that a copy's server was still to be sent. The caller holds the
        collection's lock, so it is there.
        """
        row = await self.session.get_one(MediaCollection, collection_id)
        gone: set[str] = set()
        for copy in row.copies:
            if copy.id in copy_ids:
                copy.forget()
                if not row.awaits_members(copy):
                    gone.update(copy.library_ids)
        kept = await self.member_ids_in(collection_id, set(row.library_ids) - gone)
        row.child_count = len(kept)
        self.session.add(row)
        await self.replace_members(collection_id, kept)
        return row

    async def member_ids_in(
        self, collection_id: int, library_ids: Collection[str]
    ) -> list[int]:
        """The collection's members held in any of *library_ids*, in its order."""
        rows = await self.session.exec(
            select(col(MediaItem.id))
            .join(
                MediaCollectionMember,
                col(MediaCollectionMember.media_item_id) == col(MediaItem.id),
            )
            .where(
                col(MediaCollectionMember.collection_id) == collection_id,
                in_libraries(library_ids),
            )
            .order_by(col(MediaCollectionMember.position))
        )
        return [item_id for item_id in rows.all() if item_id is not None]

    async def move_library(
        self, library_id: str, media_type: MediaType, replacement: str
    ) -> None:
        """Make collections and sets that hold a library hold its replacement.

        A collection already holding the replacement keeps that part alone.
        """
        rows = (
            await self.session.exec(
                select(MediaCollection)
                .join(
                    CollectionLibrary,
                    col(CollectionLibrary.collection_id) == col(MediaCollection.id),
                )
                .where(
                    col(CollectionLibrary.library_id) == library_id,
                    col(CollectionLibrary.media_type) == media_type,
                )
            )
        ).all()
        server_id = library_server(replacement)
        server = await self.session.get_one(MediaServer, server_id)
        spans = server.server_type is not None and (
            server.server_type.collections_span_libraries
        )
        for row in rows:
            [copy] = [c for c in row.copies if library_id in c.library_ids]
            [part] = [p for p in copy.libraries if p.library_id == library_id]
            if replacement not in row.library_ids and copy.server_id == server_id:
                part.library_id = replacement
            else:
                row.remove_library(part)
                if replacement not in row.library_ids:
                    # Another server makes its own copy at its next sync.
                    row.add_library(
                        replacement, media_type, spans=spans, criteria=part.criteria
                    )
            self.session.add(row)
        for group in await self.groups():
            ids: list[str] = (group.generator or {}).get("library_ids") or []
            if library_id in ids:
                moved = [replacement if each == library_id else each for each in ids]
                group.generator = {
                    **(group.generator or {}),
                    "library_ids": list(dict.fromkeys(moved)),
                }
                self.session.add(group)

    async def forget_unmanaged_on(self, server_ids: Collection[int]) -> None:
        """Forget servers' copies of collections Overture does not manage.

        A collection left with no copy anywhere is forgotten with them.
        """
        await self.session.exec(
            delete(CollectionCopy).where(
                col(CollectionCopy.server_id).in_(server_ids),
                _unmanaged(CollectionCopy.collection_id),
            )
        )
        await self.session.exec(
            delete(MediaCollection).where(
                _unmanaged(MediaCollection.id),
                col(MediaCollection.id).not_in(select(CollectionCopy.collection_id)),
            )
        )

    async def delete_ids(self, collection_ids: Sequence[int]) -> None:
        """Delete collections; their members go with them."""
        await self.session.exec(
            delete(MediaCollection).where(id_in(MediaCollection.id, collection_ids))
        )

    async def titles_of(self, collection_ids: Iterable[int]) -> dict[int, str]:
        """The titles of the collections *collection_ids* names that exist."""
        ids = set(collection_ids)
        rows = await self.session.exec(
            select(col(MediaCollection.id), col(MediaCollection.title)).where(
                col(MediaCollection.id).in_(ids)
            )
        )
        return {collection_id: title for collection_id, title in rows if collection_id}

    async def server_copies(self, server_id: int) -> dict[str, int]:
        """The collections with a copy on a server, by the copy's server ID."""
        rows = await self.session.exec(
            select(
                col(CollectionCopy.server_item_id), col(CollectionCopy.collection_id)
            ).where(
                col(CollectionCopy.server_id) == server_id,
                col(CollectionCopy.server_item_id).is_not(None),
            )
        )
        return {
            server_item_id: collection_id
            for server_item_id, collection_id in rows
            if server_item_id and collection_id is not None
        }

    async def rule(self, collection_id: int) -> CollectionRule | None:
        """Return the collection's sole rule."""
        return (
            await self.session.exec(
                select(CollectionRule).where(
                    col(CollectionRule.collection_id) == collection_id
                )
            )
        ).first()
