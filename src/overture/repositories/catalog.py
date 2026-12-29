"""Catalog query helpers."""

lazy from collections import defaultdict
lazy from collections.abc import Collection, Mapping, Sequence
lazy from typing import Any

lazy from sqlmodel import and_, col, or_, select
lazy from sqlmodel.ext.asyncio.session import AsyncSession

lazy from overture.catalog_contract.contract import (
    IDENTITY_FIELDS,
    Entry,
    catalog_art_url,
)
lazy from overture.db.models.asset import Asset, AssetDelivery
lazy from overture.db.models.catalog import StoredEntry
lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.session import id_in
lazy from overture.domain import CatalogMediaType, IdAgreement, MediaType
lazy from overture.utils.present import present


def same_title(ours: Mapping[str, int | str], theirs: Mapping[str, int | str]) -> bool:
    """Whether two sets of external IDs name one title.

    The most preferred ID both carry decides: a title and an entry that share
    an IMDb ID but not their TMDB ID are two titles.
    """
    shared = next(
        (name for name in IDENTITY_FIELDS if name in ours and name in theirs), None
    )
    return shared is not None and ours[shared] == theirs[shared]


def external_ids(owner: MediaItem | Entry) -> dict[str, int | str]:
    """The external IDs a title or an entry has, most preferred (TMDB) first."""
    # ty: ignore[invalid-explicit-return] -- it widens .get() over mixed keys to any value
    return {
        name: value
        for name in IDENTITY_FIELDS
        if (
            value := getattr(owner, name)
            if isinstance(owner, MediaItem)
            else owner.get(name)
        )
    }


def ids_conflict(
    ours: Mapping[str, int | str], theirs: Mapping[str, int | str]
) -> bool:
    """Whether two sets of external IDs disagree on one they both name."""
    return any(ours.get(name, value) != value for name, value in theirs.items())


class CatalogRepository:
    """Centralize lookups of catalog entries."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    @staticmethod
    def ids_agreement(item: MediaItem, entry: Entry | None) -> IdAgreement | None:
        """Say whether the IDs both carry agree; ``None`` when there is no entry."""
        if entry is None:
            return None
        conflict = ids_conflict(external_ids(item), external_ids(entry))
        return "mismatching" if conflict else "matching"

    async def match_items(self, items: Sequence[MediaItem]) -> list[Entry | None]:
        """Return the entry one of each item's IDs names, or ``None``, in input order.

        The most preferred ID that names one decides.
        """
        wanted: defaultdict[tuple[MediaType, str], set[Any]] = defaultdict(set)
        for item in items:
            for name, value in external_ids(item).items():
                wanted[item.media_type, name].add(value)
        if not wanted:
            return [None] * len(items)
        found: dict[tuple[str, str, int | str], Entry] = {}
        stmt = select(StoredEntry).where(
            or_(
                *(
                    and_(
                        col(StoredEntry.media_type) == CatalogMediaType(media_type),
                        id_in(getattr(StoredEntry, name), values),
                    )
                    for (media_type, name), values in wanted.items()
                )
            )
        )
        for row in await self.session.exec(stmt):
            for name, value in external_ids(row.entry).items():
                found.setdefault((row.media_type, name, value), row.entry)
        return [
            next(
                (
                    entry
                    for name, value in external_ids(item).items()
                    if (entry := found.get((item.media_type, name, value)))
                ),
                None,
            )
            for item in items
        ]

    @staticmethod
    def own(
        items: Sequence[MediaItem], matched: Sequence[Entry | None]
    ) -> list[Entry | None]:
        """Keep each of *matched*, by :meth:`match_items`, that is its item's own.

        A match by a later ID can be another title's, which the library flags
        as mismatching IDs but never gives the other title's art or theme.
        """
        return [
            entry
            if entry is not None and same_title(external_ids(item), external_ids(entry))
            else None
            for item, entry in zip(items, matched, strict=True)
        ]

    async def own_items(self, items: Sequence[MediaItem]) -> list[Entry | None]:
        """Return each item's own entry, or ``None``, in input order.

        See :meth:`own`.
        """
        return self.own(items, await self.match_items(items))

    async def by_tmdb_id(
        self, media_type: CatalogMediaType, tmdb_ids: Collection[int]
    ) -> dict[int, Entry]:
        """Return the entries of a media type with these TMDB IDs, by ID."""
        stmt = select(StoredEntry).where(
            col(StoredEntry.media_type) == media_type,
            id_in(StoredEntry.tmdb_id, tmdb_ids),
        )
        return {
            present(row.tmdb_id, "The entry's TMDB ID"): row.entry
            for row in await self.session.exec(stmt)
        }

    async def list_entries(self, media_type: CatalogMediaType) -> list[Entry]:
        """Return every entry of a media type."""
        stmt = select(StoredEntry).where(col(StoredEntry.media_type) == media_type)
        return [row.entry for row in await self.session.exec(stmt)]

    async def find(
        self, media_type: CatalogMediaType, field: str, value: int | str
    ) -> Entry | None:
        """Return the entry of a media type with one identifier."""
        stmt = select(StoredEntry).where(
            col(StoredEntry.media_type) == media_type,
            col(getattr(StoredEntry, field)) == value,
        )
        row = (await self.session.exec(stmt)).first()
        return None if row is None else row.entry

    async def local_art(
        self, *, collections: bool, owner_ids: Collection[int]
    ) -> dict[int, dict[str, str]]:
        """The content Overture holds for the library's selected catalog art, by owner.

        Each item's (or, with *collections*, collection's) art that selects a
        catalog link and holds its content, as the content's hash by the
        link's canonical form. A title's content counts only while the file in
        its folder holds it: a file replaced outside Overture is other art.
        """
        owner = Asset.collection_id if collections else Asset.media_item_id
        on_disk = (
            select(AssetDelivery.id)
            .where(
                col(AssetDelivery.asset_id) == col(Asset.id),
                col(AssetDelivery.server_id).is_(None),
                col(AssetDelivery.observed_hash) == col(Asset.content_hash),
            )
            .exists()
        )
        found: dict[int, dict[str, str]] = {}
        result = await self.session.exec(
            select(col(owner), Asset.url, Asset.content_hash).where(
                id_in(owner, owner_ids),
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
            found.setdefault(present(owner_id, "The art's owner"), {})[canonical] = (
                present(file_hash, "The art's content")
            )
        return found
