"""Media item query helpers."""

lazy from collections.abc import Collection, Mapping
lazy from datetime import datetime
lazy from pathlib import Path
lazy from typing import Any, NamedTuple

lazy from sqlalchemy import ColumnElement
lazy from sqlalchemy.orm import raiseload
lazy from sqlalchemy.sql.base import ExecutableOption
lazy from sqlmodel import and_, case, col, delete, exists, or_, select, update
lazy from sqlmodel.ext.asyncio.session import AsyncSession
lazy from sqlmodel.sql.expression import SelectOfScalar

lazy from overture.catalog_contract.contract import IDENTITY_FIELDS
lazy from overture.db.models.asset import SELECTED, Asset, AssetDelivery
lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.models.media_item_copy import MediaItemCopy
lazy from overture.db.models.season import Season
lazy from overture.db.session import id_in
lazy from overture.db.tables import related, select_columns
lazy from overture.domain import (
    MediaType,
    ServerAsset,
    media_sort_key,
    text_sort_key,
)
lazy from overture.repositories.copies import in_libraries, not_removed, on_server
lazy from overture.utils.path import folder_key
lazy from overture.utils.present import present


def _without_assets() -> ExecutableOption:
    """Leave a title's assets unloaded: reading them raises rather than finds none."""
    return raiseload(related(MediaItem.assets))


def _folder_variants(path: str) -> set[str]:
    """Return every spelling a stored folder path may have for *path*."""
    stripped = path.rstrip("/\\")
    posix, windows = stripped.replace("\\", "/"), stripped.replace("/", "\\")
    return {
        path,
        stripped,
        f"{stripped}/",
        f"{stripped}\\",
        posix,
        windows,
        f"{posix}/",
        f"{windows}\\",
    }


class TmdbTarget(NamedTuple):
    """A title whose TMDB facts are read."""

    item_id: int
    media_type: MediaType
    tmdb_id: int


class MediaItemRepository:
    """Centralize recurring media-item persistence operations."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def find_by_copy(
        self,
        server_id: int,
        server_item_id: str,
        media_type: MediaType,
    ) -> MediaItem | None:
        """Return the title a server keeps as *server_item_id*."""
        stmt = (
            select(MediaItem)
            .join(MediaItemCopy, col(MediaItemCopy.media_item_id) == MediaItem.id)
            .where(
                col(MediaItemCopy.server_id) == server_id,
                col(MediaItemCopy.media_type) == media_type,
                col(MediaItemCopy.server_item_id) == server_item_id,
            )
        )
        return (await self.session.exec(stmt)).first()

    async def find_by_copies(
        self, server_id: int, server_item_ids: Collection[str]
    ) -> dict[tuple[str, MediaType], MediaItem]:
        """Return the titles a server keeps as *server_item_ids*, by ID and type.

        The titles are only identified: their assets are not loaded.
        """
        found: dict[tuple[str, MediaType], MediaItem] = {}
        rows = await self.session.exec(
            select(MediaItem, col(MediaItemCopy.server_item_id))
            .options(_without_assets())
            .join(
                MediaItemCopy,
                col(MediaItemCopy.media_item_id) == col(MediaItem.id),
            )
            .where(
                col(MediaItemCopy.server_id) == server_id,
                id_in(MediaItemCopy.server_item_id, server_item_ids),
                col(MediaItemCopy.media_type) == col(MediaItem.media_type),
            )
        )
        for item, server_item_id in rows.all():
            found[server_item_id, item.media_type] = item
        return found

    async def find_by_external_ids(
        self,
        ids: Mapping[str, int | str],
        media_type: MediaType,
        *,
        server_id: int | None = None,
        folder_path: str | None = None,
    ) -> list[MediaItem]:
        """Return the titles with any of the external IDs, best match first.

        TMDB's ID counts before TVDB's.

        A server's item never matches a title another server holds in another
        folder: those are other files of the same title, each with its own
        artwork. A title without a copy on *server_id* comes first, so each
        server's copies spread over the titles before doubling up.

        ORDER BY over a CASE preserves provider priority in a single query.
        """
        matches = [
            (rank, col(getattr(MediaItem, name)) == ids[name])
            for rank, name in enumerate(IDENTITY_FIELDS)
            if name in ids
        ]
        if not matches:
            return []

        priority = case(*((clause, rank) for rank, clause in matches), else_=None)
        stmt = select(MediaItem).where(
            col(MediaItem.media_type) == media_type,
            or_(*(clause for _rank, clause in matches)),
        )

        order_clauses: list[ColumnElement[Any]] = []
        if folder_path is not None and server_id is not None:
            elsewhere = exists().where(
                col(MediaItemCopy.media_item_id) == col(MediaItem.id),
                col(MediaItemCopy.server_id) != server_id,
            )
            stmt = stmt.where(
                ~and_(
                    col(MediaItem.folder_path).is_not(None),
                    col(MediaItem.folder_path).notin_(_folder_variants(folder_path)),
                    elsewhere,
                )
            )
        if server_id is not None:
            order_clauses.append(on_server(server_id).asc())
        order_clauses.extend((not_removed().desc(), priority))

        return list((await self.session.exec(stmt.order_by(*order_clauses))).all())

    async def movies_by_tmdb_ids(
        self, tmdb_ids: Collection[int]
    ) -> dict[int | None, list[MediaItem]]:
        """Return the stored movies of each TMDB ID.

        A movie no server holds any more is returned only when none of its ID
        is still held.
        """
        rows = await self.session.exec(
            select(MediaItem)
            .where(
                col(MediaItem.media_type) == MediaType.MOVIE,
                col(MediaItem.tmdb_id).in_(tmdb_ids),
            )
            .order_by(~not_removed(), col(MediaItem.id))
        )
        found: dict[int | None, list[MediaItem]] = {}
        for item in rows.all():
            held = found.setdefault(item.tmdb_id, [])
            if not held or item.server_removed_at is None:
                held.append(item)
        return found

    async def ids_by_tmdb_ids(
        self, media_type: MediaType, tmdb_ids: Collection[int]
    ) -> dict[int, int]:
        """Return item IDs keyed by TMDB ID, preferring items still present."""
        if not tmdb_ids:
            return {}
        result = await self.session.exec(
            select(MediaItem.tmdb_id, MediaItem.id)
            .where(
                col(MediaItem.media_type) == media_type,
                col(MediaItem.tmdb_id).in_(tmdb_ids),
            )
            .order_by(not_removed())
        )
        # Present items sort last, so they win.
        return {
            tmdb_id: item_id
            for tmdb_id, item_id in result.all()
            if tmdb_id is not None and item_id is not None
        }

    async def find_by_folder_path(
        self, folder_path: str, media_type: MediaType
    ) -> list[MediaItem]:
        """Return the titles in a folder, those still on a server first."""
        stmt = (
            select(MediaItem)
            .where(
                col(MediaItem.folder_path).in_(_folder_variants(folder_path)),
                col(MediaItem.media_type) == media_type,
            )
            .order_by(not_removed().desc())
        )
        return list((await self.session.exec(stmt)).all())

    async def by_folder_paths(self, folders: Collection[str]) -> dict[str, MediaItem]:
        """Return the items stored at *folders*, keyed by the folder asked for.

        Separators and trailing slashes do not matter. A visible item wins
        over a removed one at the same folder.
        """
        wanted = {folder_key(folder): folder for folder in folders}
        if not wanted:
            return {}
        rows = await self.session.exec(
            select(MediaItem)
            .options(_without_assets())
            .where(
                col(MediaItem.folder_path).in_(
                    {
                        variant
                        for folder in folders
                        for variant in _folder_variants(folder)
                    }
                )
            )
            .order_by(not_removed().desc())
        )
        found: dict[str, MediaItem] = {}
        for item in rows.all():
            folder = present(item.folder_path, "The item's folder")
            found.setdefault(wanted[folder_key(folder)], item)
        return found

    async def list_run_targets(
        self,
        library_ids: list[str] | None = None,
        *,
        item_ids: list[int] | None = None,
        include_unmonitored: bool = False,
        after_id: int = 0,
        limit: int | None = None,
    ) -> list[MediaItem]:
        """Return present items in either scope, monitored unless opted out.

        Items without a local folder are left out: an Assets run writes files.
        """
        stmt = _run_scope(
            select(MediaItem),
            library_ids,
            item_ids=item_ids,
            include_unmonitored=include_unmonitored,
            after_id=after_id,
        )
        if limit is not None:
            stmt = stmt.limit(limit)
        result = await self.session.exec(stmt)
        return sorted(
            result.all(),
            key=lambda item: media_sort_key(item.media_type, item.title, item.id),
        )

    async def run_target_ids_keeping_files(
        self,
        library_ids: list[str] | None,
        *,
        kinds: Collection[ServerAsset],
        item_ids: list[int] | None,
        include_unmonitored: bool,
        after_id: int,
        limit: int,
    ) -> list[int]:
        """Return the IDs of run targets whose held content has a recorded file.

        Of the item's and its seasons' assets of *kinds*, one holds its saved
        selection, and a theme holds any file in place.
        """
        kept = (
            col(Asset.kind).in_(kinds),
            or_(col(Asset.kind) == ServerAsset.THEME, SELECTED),
            select(AssetDelivery.id)
            .where(
                col(AssetDelivery.asset_id) == Asset.id,
                col(AssetDelivery.server_id).is_(None),
                col(AssetDelivery.observed_hash).is_not(None),
            )
            .exists(),
        )
        keeps = or_(
            select(Asset.id)
            .where(col(Asset.media_item_id) == MediaItem.id, *kept)
            .exists(),
            select(Asset.id)
            .join(Season, col(Season.id) == col(Asset.season_id))
            .where(col(Season.media_item_id) == MediaItem.id, *kept)
            .exists(),
        )
        stmt = _run_scope(
            select(MediaItem.id),
            library_ids,
            item_ids=item_ids,
            include_unmonitored=include_unmonitored,
            after_id=after_id,
        ).where(keeps)
        return [
            item_id for item_id in await self.session.exec(stmt.limit(limit)) if item_id
        ]

    async def list_with_folder_paths(
        self,
        *,
        item_ids: Collection[int] | None,
        after_id: int,
        limit: int,
        monitored: bool = False,
    ) -> list[MediaItem]:
        """Return a page of visible items, whose local files can be inspected.

        Only the monitored ones with *monitored*.
        """
        stmt = select(MediaItem).where(
            col(MediaItem.folder_path).is_not(None),
            not_removed(),
            col(MediaItem.id) > after_id,
        )
        if item_ids is not None:
            stmt = stmt.where(id_in(MediaItem.id, item_ids))
        if monitored:
            stmt = stmt.where(col(MediaItem.monitored).is_(True))
        rows = await self.session.exec(stmt.order_by(col(MediaItem.id)).limit(limit))
        return list(rows.all())

    async def visible_ids_by_identity(
        self,
        media_type: MediaType,
        identities: Collection[tuple[str, int | str]] | None,
    ) -> dict[tuple[str, int | str], tuple[int, dict[str, int | str]]]:
        """Return visible items keyed by each ``(field, value)`` they carry.

        Each is its ID and every external ID it carries, by field.
        """
        columns = [col(getattr(MediaItem, field)) for field in IDENTITY_FIELDS]
        stmt = select_columns([col(MediaItem.id), *columns]).where(
            col(MediaItem.media_type) == media_type,
            not_removed(),
        )
        if identities is not None:
            if not identities:
                return {}
            stmt = stmt.where(
                or_(
                    *(
                        col(getattr(MediaItem, name)) == value
                        for name, value in identities
                    )
                )
            )
        found: dict[tuple[str, int | str], tuple[int, dict[str, int | str]]] = {}
        for item_id, *values in await self.session.exec(stmt):
            carried: dict[str, int | str] = {
                field: value
                for field, value in zip(IDENTITY_FIELDS, values, strict=True)
                if value is not None
            }
            for field, value in carried.items():
                found.setdefault((field, value), (item_id, carried))
        return found

    async def titles_needing_tmdb_facts(
        self,
        checked_before: datetime,
        *,
        library_ids: list[str] | None = None,
        item_ids: list[int] | None = None,
    ) -> list[TmdbTarget]:
        """Visible titles whose TMDB facts were never or long ago read.

        A show no server holds is always among them, whatever the libraries: it
        has its seasons from TMDB.
        """
        unserved_show = and_(
            col(MediaItem.media_type) == MediaType.SHOW,
            ~exists().where(col(MediaItemCopy.media_item_id) == col(MediaItem.id)),
        )
        stmt = select(MediaItem.id, MediaItem.media_type, MediaItem.tmdb_id).where(
            not_removed(),
            col(MediaItem.tmdb_id).is_not(None),
            or_(
                col(MediaItem.tmdb_checked_id).is_(None),
                col(MediaItem.tmdb_checked_id) != col(MediaItem.tmdb_id),
                col(MediaItem.tmdb_checked_at) < checked_before,
                unserved_show,
            ),
        )
        if library_ids:
            stmt = stmt.where(or_(in_libraries(library_ids), unserved_show))
        if item_ids is not None:
            stmt = stmt.where(id_in(MediaItem.id, item_ids))
        return [
            TmdbTarget(item_id, MediaType(media_type), tmdb_id)
            for item_id, media_type, tmdb_id in await self.session.exec(stmt)
            if item_id is not None and tmdb_id is not None
        ]

    async def folder_paths(self) -> list[str]:
        """Return every stored media item folder path."""
        stmt = select(MediaItem.folder_path).where(
            col(MediaItem.folder_path).is_not(None)
        )
        result = await self.session.exec(stmt)
        return [path for path in result.all() if path]

    async def item_folders(self, item_ids: list[int]) -> list[tuple[str, MediaType]]:
        """Return the folder and media type of each present item with a folder."""
        stmt = select(MediaItem.folder_path, MediaItem.media_type).where(
            id_in(MediaItem.id, item_ids),
            col(MediaItem.folder_path).is_not(None),
            not_removed(),
        )
        result = await self.session.exec(stmt)
        return [
            (path, MediaType(media_type)) for path, media_type in result.all() if path
        ]

    async def folder_roots(self) -> dict[str, list[str]]:
        """Return unique parent roots from visible media item folder paths."""
        stmt = select(MediaItem.folder_path, MediaItem.media_type).where(
            col(MediaItem.folder_path).is_not(None),
            not_removed(),
        )
        result = await self.session.exec(stmt)

        roots: dict[str, set[str]] = {
            media_type.plural: set() for media_type in MediaType
        }
        for folder_path, media_type in result.all():
            folder = present(folder_path, "The item's folder")
            roots[MediaType(media_type).plural].add(str(Path(folder).parent))

        return {
            name: sorted(values, key=text_sort_key) for name, values in roots.items()
        }

    async def list_visible(
        self, media_type: MediaType | None = None
    ) -> list[MediaItem]:
        """Return every visible item, optionally of one type, in library order.

        The items come without their assets, which a list reads as columns
        (``AssetRepository.of_items``); reading them raises.
        """
        stmt = select(MediaItem).options(_without_assets()).where(not_removed())
        if media_type:
            stmt = stmt.where(col(MediaItem.media_type) == media_type)
        return sorted(
            (await self.session.exec(stmt)).all(),
            key=lambda item: media_sort_key(item.media_type, item.title, item.id),
        )

    async def mark_synced(self, item_ids: list[int], when: datetime) -> None:
        """Stamp many items as synced at once."""
        await self.session.exec(
            update(MediaItem)
            .where(col(MediaItem.id).in_(item_ids))
            .values(last_synced_at=when)
        )

    async def set_monitored(
        self, item_ids: Collection[int], *, monitored: bool
    ) -> list[int]:
        """Set whether items are monitored; return those there are."""
        changed = await self.session.exec(
            update(MediaItem)
            .where(id_in(MediaItem.id, item_ids))
            .values(monitored=monitored)
            .returning(col(MediaItem.id))
        )
        return list(changed.scalars())

    async def delete(self, item_ids: Collection[int]) -> list[int]:
        """Delete items; return those there were."""
        deleted = await self.session.exec(
            delete(MediaItem)
            .where(id_in(MediaItem.id, item_ids))
            .returning(col(MediaItem.id))
        )
        return list(deleted.scalars())

    async def delete_removed_before(self, cutoff: datetime) -> int:
        """Delete items the media server dropped before *cutoff*.

        Seasons, artwork, and download jobs go with them through the cascading
        foreign keys, so this is the whole retention pass for a removed item.
        """
        stmt = delete(MediaItem).where(
            ~not_removed(),
            col(MediaItem.server_removed_at) < cutoff,
        )
        result = await self.session.exec(stmt)
        return result.rowcount or 0


def _run_scope[S: SelectOfScalar[Any]](
    stmt: S,
    library_ids: list[str] | None,
    *,
    item_ids: list[int] | None,
    include_unmonitored: bool,
    after_id: int,
) -> S:
    """Narrow *stmt* to the present items an Assets run targets, from *after_id* on."""
    stmt = stmt.where(
        not_removed(),
        col(MediaItem.folder_path).is_not(None),
    )
    if item_ids is not None:
        stmt = stmt.where(id_in(MediaItem.id, item_ids))
    if not include_unmonitored:
        stmt = stmt.where(col(MediaItem.monitored).is_(True))
    if library_ids:
        stmt = stmt.where(in_libraries(library_ids))
    return stmt.where(col(MediaItem.id) > after_id).order_by(col(MediaItem.id))
