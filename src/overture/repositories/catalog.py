"""Catalog query helpers."""

lazy from collections.abc import Collection, Iterator, Sequence
lazy from itertools import batched
lazy from typing import Literal, Protocol

lazy from sqlmodel import and_, col, delete, or_, select
lazy from sqlmodel.ext.asyncio.session import AsyncSession

lazy from ..catalog_contract.contract import IDENTITY_FIELDS, catalog_art_url
lazy from ..db.models.asset import Asset, AssetDelivery
lazy from ..db.models.catalog import (
    CatalogCollection,
    CatalogItem,
    CatalogItemSeason,
)
lazy from ..db.session import CHUNK_SIZE
lazy from ..domain import AssetStatus, MediaType

#: One external identifier: media type, ID field name, and its value.
type _ExternalId = tuple[str, str, int | str]


class ExternalIdentity(Protocol):
    """Any stored or projected title carrying external IDs."""

    @property
    def id(self) -> int | None: ...

    @property
    def media_type(self) -> MediaType | str: ...

    @property
    def tmdb_id(self) -> int | None: ...

    @property
    def tvdb_id(self) -> int | None: ...

    @property
    def imdb_id(self) -> str | None: ...


class CatalogRepository:
    """Centralize catalog item and season lookups."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def clear_catalog(self) -> None:
        """Delete every persisted catalog row.

        Seasons hang off their item through a cascading foreign key, so
        removing the items removes them too.
        """
        await self.session.exec(delete(CatalogItem))
        await self.session.exec(delete(CatalogCollection))
        await self.session.flush()

    async def collections_by_tmdb_id(
        self, tmdb_ids: Collection[int]
    ) -> dict[int, CatalogCollection]:
        """Return the catalog's collections with these TMDB collection IDs."""
        found: dict[int, CatalogCollection] = {}
        for batch in batched(tmdb_ids, CHUNK_SIZE, strict=False):
            stmt = select(CatalogCollection).where(
                col(CatalogCollection.tmdb_id).in_(batch)
            )
            found.update(
                (collection.tmdb_id, collection)
                for collection in await self.session.exec(stmt)
            )
        return found

    @staticmethod
    def _external_ids(item: ExternalIdentity | CatalogItem) -> Iterator[_ExternalId]:
        """Yield the item's usable external IDs, most preferred (TMDB) first."""
        for field in IDENTITY_FIELDS:
            value = getattr(item, field)
            if value not in {None, ""}:
                yield (str(item.media_type), field, value)

    @classmethod
    def ids_agreement(
        cls, item: ExternalIdentity, public_item: CatalogItem | None
    ) -> Literal["matching", "mismatching"] | None:
        """Say whether the IDs both carry agree; ``None`` when there is no entry."""
        if public_item is None:
            return None
        ours = {field: value for _, field, value in cls._external_ids(item)}
        conflict = any(
            ours.get(field, value) != value
            for _, field, value in cls._external_ids(public_item)
        )
        return "mismatching" if conflict else "matching"

    async def items_by_media_item_id(
        self, items: Sequence[ExternalIdentity]
    ) -> dict[int, CatalogItem]:
        """Return the catalog row for each stored item, bounded per query."""
        return {
            item.id: public_item
            for item, public_item in zip(
                items, await self.match_items(items), strict=True
            )
            if item.id is not None and public_item is not None
        }

    async def match_items(
        self, items: Sequence[ExternalIdentity]
    ) -> list[CatalogItem | None]:
        """Return each item's catalog row, or ``None``, in input order.

        External IDs are queried in chunks bounded by ``CHUNK_SIZE`` so huge
        libraries stay within SQLite's bind-parameter limit while still resolving
        standard libraries in a single query.
        """
        wanted = {
            external_id for item in items for external_id in self._external_ids(item)
        }
        if not wanted:
            return [None] * len(items)

        by_external_id: dict[_ExternalId, CatalogItem] = {}
        for batch in batched(sorted(wanted, key=str), CHUNK_SIZE, strict=False):
            grouped: dict[tuple[str, str], list[int | str]] = {}
            for media_type, field, value in batch:
                grouped.setdefault((media_type, field), []).append(value)
            result = await self.session.exec(
                select(CatalogItem).where(
                    or_(
                        *(
                            and_(
                                col(CatalogItem.media_type) == media_type,
                                col(getattr(CatalogItem, field)).in_(values),
                            )
                            for (media_type, field), values in grouped.items()
                        )
                    )
                )
            )
            for public_item in result.all():
                for external_id in self._external_ids(public_item):
                    by_external_id.setdefault(external_id, public_item)

        return [
            next(
                (
                    public_item
                    for external_id in self._external_ids(item)
                    if (public_item := by_external_id.get(external_id))
                ),
                None,
            )
            for item in items
        ]

    async def list_items(
        self, media_type: MediaType, tmdb_ids: Collection[int] | None = None
    ) -> list[CatalogItem]:
        """Return catalog entries of a media type, optionally limited to TMDB IDs."""
        stmt = select(CatalogItem).where(col(CatalogItem.media_type) == media_type)
        if tmdb_ids is not None:
            stmt = stmt.where(col(CatalogItem.tmdb_id).in_(tmdb_ids))
        return list((await self.session.exec(stmt)).all())

    async def find_item(
        self, media_type: MediaType, field: str, value: int | str
    ) -> CatalogItem | None:
        """Return the catalog entry of a media type with one identifier."""
        stmt = select(CatalogItem).where(
            col(CatalogItem.media_type) == media_type,
            col(getattr(CatalogItem, field)) == value,
        )
        return (await self.session.exec(stmt)).first()

    async def list_collections(self) -> list[CatalogCollection]:
        """Return every catalog collection."""
        return list((await self.session.exec(select(CatalogCollection))).all())

    async def list_seasons(self, catalog_item_id: int) -> list[CatalogItemSeason]:
        """Return catalog seasons for an item ordered by season number."""
        result = await self.session.exec(
            select(CatalogItemSeason)
            .where(col(CatalogItemSeason.catalog_item_id) == catalog_item_id)
            .order_by(col(CatalogItemSeason.season_num))
        )
        return list(result.all())

    async def season_posters_by_item_ids(
        self, catalog_item_ids: set[int]
    ) -> dict[int, dict[int, str]]:
        """Return poster URLs by season number, keyed by public item ID."""
        if not catalog_item_ids:
            return {}
        posters: dict[int, dict[int, str]] = {}
        for batch in batched(catalog_item_ids, CHUNK_SIZE, strict=False):
            result = await self.session.exec(
                select(
                    CatalogItemSeason.catalog_item_id,
                    CatalogItemSeason.season_num,
                    CatalogItemSeason.poster_url,
                ).where(
                    col(CatalogItemSeason.catalog_item_id).in_(batch),
                    col(CatalogItemSeason.poster_url).is_not(None),
                )
            )
            for public_item_id, season_num, poster_url in result.all():
                if public_item_id is not None and poster_url is not None:
                    posters.setdefault(public_item_id, {})[season_num] = poster_url
        return posters

    async def local_art(
        self, *, collections: bool, owner_ids: Collection[int]
    ) -> dict[int, dict[str, str]]:
        """The content Overture holds for the library's selected catalog art, by owner.

        Each item's (or, with *collections*, collection's) art that selects a
        catalog link and holds its content, as the content's hash by the
        link's canonical form. A title's content counts only while the file in
        its folder holds it, which its complete status says of a title with a
        folder: a file replaced outside Overture is other art.
        """
        owner = col(Asset.collection_id if collections else Asset.media_item_id)
        in_folder = (
            select(AssetDelivery.id)
            .where(
                col(AssetDelivery.asset_id) == col(Asset.id),
                col(AssetDelivery.server_id).is_(None),
            )
            .exists()
        )
        on_disk = and_(col(Asset.status) == AssetStatus.COMPLETE, in_folder)
        found: dict[int, dict[str, str]] = {}
        for chunk in batched(owner_ids, CHUNK_SIZE, strict=False):
            result = await self.session.exec(
                select(owner, Asset.url, Asset.content_hash).where(
                    owner.in_(chunk),
                    col(Asset.url).is_not(None),
                    col(Asset.content_hash).is_not(None),
                    *(() if collections else (on_disk,)),
                )
            )
            for owner_id, url, file_hash in result.all():
                if owner_id is None or url is None or file_hash is None:
                    continue
                try:
                    canonical = catalog_art_url(url)
                except ValueError:
                    continue
                found.setdefault(owner_id, {})[canonical] = file_hash
        return found
