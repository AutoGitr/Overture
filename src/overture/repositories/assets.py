"""Titles' assets read as columns, for views of many titles at once."""

lazy from collections.abc import Collection

lazy from sqlmodel import and_, col
lazy from sqlmodel.ext.asyncio.session import AsyncSession

lazy from overture.db.models.asset import (
    Asset,
    AssetDelivery,
    AssetRow,
    DeliveryRow,
    TitleAssetRows,
)
lazy from overture.db.session import id_in
lazy from overture.db.tables import select_columns

_ASSET_COLUMNS = [getattr(Asset, name) for name in AssetRow._fields[:-1]]
_DELIVERY_COLUMNS = [getattr(AssetDelivery, name) for name in DeliveryRow._fields]


class AssetRepository:
    """Read titles' assets without loading them as ORM objects."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def of_items(self, item_ids: Collection[int]) -> dict[int, TitleAssetRows]:
        """Return each title's assets, by title; a title without any holds none."""
        found = {item_id: TitleAssetRows([]) for item_id in item_ids}
        columns = [Asset.media_item_id, *_ASSET_COLUMNS, *_DELIVERY_COLUMNS]
        rows = await self.session.exec(
            select_columns(columns)
            .outerjoin(
                AssetDelivery,
                and_(
                    col(AssetDelivery.asset_id) == col(Asset.id),
                    col(AssetDelivery.server_id).is_(None),
                ),
            )
            .where(id_in(Asset.media_item_id, item_ids))
        )
        for item_id, *values in rows.all():
            asset = values[: len(_ASSET_COLUMNS)]
            local = values[len(_ASSET_COLUMNS) :]
            # An asset without a local delivery joins a row of NULLs.
            deliveries = () if local[2] is None else (DeliveryRow(*local),)
            found[item_id].assets.append(AssetRow._make([*asset, deliveries]))
        return found
