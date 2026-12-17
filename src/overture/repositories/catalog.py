"""Catalog query helpers."""

lazy from collections.abc import Collection, Iterator, Mapping, Sequence
lazy from itertools import batched

lazy from sqlmodel import and_, col, delete, or_, select
lazy from sqlmodel.ext.asyncio.session import AsyncSession

lazy from overture.catalog_contract.contract import IDENTITY_FIELDS, catalog_art_url
lazy from overture.db.models.asset import Asset, AssetDelivery
lazy from overture.db.models.catalog import (
    CatalogCollection,
    CatalogItem,
    CatalogItemSeason,
)
lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.session import CHUNK_SIZE
lazy from overture.domain import AssetStatus, IdAgreement, MediaType
lazy from overture.utils.present import present

#: One external identifier: media type, ID field name, and its value.
type _ExternalId = tuple[str, str, int | str]


def same_title(ours: Mapping[str, int | str], theirs: Mapping[str, int | str]) -> bool:
    """Whether two sets of external IDs name one title.

    The most preferred ID both carry decides: a title and an entry that share
    an IMDb ID but not their TMDB ID are two titles.
    """
    shared = next(
        (name for name in IDENTITY_FIELDS if name in ours and name in theirs), None
    )
    return shared is not None and ours[shared] == theirs[shared]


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
    def _external_ids(item: MediaItem | CatalogItem) -> Iterator[_ExternalId]:
        """Yield the item's usable external IDs, most preferred (TMDB) first."""
        for field in IDENTITY_FIELDS:
            value: str | int | None = getattr(item, field)
            if value is not None and value != "":
                yield (item.media_type, field, value)

    @classmethod
    def ids_agreement(
        cls, item: MediaItem, public_item: CatalogItem | None
    ) -> IdAgreement | None:
        """Say whether the IDs both carry agree; ``None`` when there is no entry."""
        if public_item is None:
            return None
        ours = {field: value for _, field, value in cls._external_ids(item)}
        conflict = any(
            ours.get(field, value) != value
            for _, field, value in cls._external_ids(public_item)
        )
        return "mismatching" if conflict else "matching"

    async def match_items(self, items: Sequence[MediaItem]) -> list[CatalogItem | None]:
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

    @classmethod
    def is_own(cls, item: MediaItem, public_item: CatalogItem) -> bool:
        """Whether a matched entry is the title's own, to take its art from.

        A match by a later ID can be another title's, which the library flags
        as mismatching IDs but never gives the other title's art or theme.
        """
        return same_title(
            {name: value for _, name, value in cls._external_ids(item)},
            {name: value for _, name, value in cls._external_ids(public_item)},
        )

    @classmethod
    def own(
        cls, items: Sequence[MediaItem], matched: Sequence[CatalogItem | None]
    ) -> list[CatalogItem | None]:
        """Keep each of *matched*, by :meth:`match_items`, that is its item's own.

        See :meth:`is_own`.
        """
        return [
            entry if entry is not None and cls.is_own(item, entry) else None
            for item, entry in zip(items, matched, strict=True)
        ]

    async def own_items(self, items: Sequence[MediaItem]) -> list[CatalogItem | None]:
        """Return each item's own catalog row, or ``None``, in input order.

        See :meth:`is_own`.
        """
        return self.own(items, await self.match_items(items))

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
                owner = present(public_item_id, "The season's catalog item")
                posters.setdefault(owner, {})[season_num] = present(
                    poster_url, "The season's poster"
                )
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
                try:
                    canonical = catalog_art_url(present(url, "The art's link"))
                except ValueError:
                    continue
                found.setdefault(present(owner_id, "The art's owner"), {})[
                    canonical
                ] = present(file_hash, "The art's content")
        return found
