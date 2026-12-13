"""Titles' assets read as columns, for views of many titles at once."""

lazy from collections.abc import Collection
lazy from itertools import batched
lazy from typing import Any, NamedTuple, cast

lazy from sqlmodel import and_, col, select
lazy from sqlmodel.ext.asyncio.session import AsyncSession
lazy from sqlmodel.sql.expression import Select

lazy from overture.db.models.asset import Asset, AssetDelivery
lazy from overture.db.session import CHUNK_SIZE
lazy from overture.domain import (
    ArtStyle,
    AssetStatus,
    DeliveryChannel,
    ServerAsset,
    ThemeIdSource,
)
lazy from overture.utils.art_urls import PublicArtUrl


class DeliveryRow(NamedTuple):
    """The columns of a delivery that reading its asset needs."""

    server_id: int | None
    server_item_id: str | None
    channel: DeliveryChannel
    observed_hash: str | None
    file_mtime_ns: int | None
    file_size: int | None
    fingerprint: str | None
    width: int | None
    height: int | None
    duration: int | None


class AssetRow(NamedTuple):
    """The columns of a title's asset that a view of the title reads."""

    kind: ServerAsset
    status: AssetStatus
    url: PublicArtUrl | None
    upload_hash: str | None
    generated_style: ArtStyle | None
    width: int | None
    height: int | None
    duration: int | None
    youtube_id: str | None
    youtube_id_source: ThemeIdSource | None
    youtube_title: str | None
    youtube_duration: int | None
    #: The delivery to the title's own folder, if any: a title has no other.
    deliveries: tuple[DeliveryRow, ...]


class TitleAssetRows(NamedTuple):
    """A title's poster, background and theme, as rows."""

    assets: list[AssetRow]


_ASSET_COLUMNS = [getattr(Asset, name) for name in AssetRow._fields[:-1]]
_DELIVERY_COLUMNS = [getattr(AssetDelivery, name) for name in DeliveryRow._fields]


class AssetRepository:
    """Read titles' assets without loading them as ORM objects."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def of_items(self, item_ids: Collection[int]) -> dict[int, TitleAssetRows]:
        """Return each title's assets, by title; a title without any holds none."""
        found = {item_id: TitleAssetRows([]) for item_id in item_ids}
        for batch in batched(item_ids, CHUNK_SIZE, strict=False):
            rows = await self.session.exec(
                cast(
                    "Select[Any]",
                    select(Asset.media_item_id, *_ASSET_COLUMNS, *_DELIVERY_COLUMNS),
                )
                .outerjoin(
                    AssetDelivery,
                    and_(
                        col(AssetDelivery.asset_id) == col(Asset.id),
                        col(AssetDelivery.server_id).is_(None),
                    ),
                )
                .where(col(Asset.media_item_id).in_(batch))
            )
            for item_id, *values in rows.all():
                asset = values[: len(_ASSET_COLUMNS)]
                local = values[len(_ASSET_COLUMNS) :]
                # An asset without a local delivery joins a row of NULLs.
                deliveries = () if local[2] is None else (DeliveryRow(*local),)
                found[item_id].assets.append(AssetRow._make([*asset, deliveries]))
        return found
