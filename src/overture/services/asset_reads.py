"""How a title's asset rows read as responses, in full and in list views."""

lazy from overture.db.ledger import (
    AssetFacts,
    FileFacts,
    HoldsAssets,
    art_source,
    dimensions,
    holds_content,
    local_file,
    read_asset,
    selection,
    shows_something,
)
lazy from overture.db.models.asset import Asset, AssetDelivery
lazy from overture.db.models.media_collection import MediaCollection
lazy from overture.db.models.media_item import MediaItem
lazy from overture.domain import ServerAsset
lazy from overture.schemas.assets import (
    ArtAssetSummary,
    AssetDeliveryRead,
    AssetFileRead,
    AssetRead,
    ThemeAssetSummary,
    TitleAssets,
    TitleAssetsSummary,
)
lazy from overture.utils.art_urls import art_preview_url


def _delivery_read(row: AssetDelivery, asset: Asset) -> AssetDeliveryRead:
    return AssetDeliveryRead(
        server_id=row.server_id,
        channel=row.channel,
        required=row.required,
        delivered=holds_content(row, asset),
        present=shows_something(row),
        checked_at=row.checked_at,
    )


def _preview_url(asset: AssetFacts) -> str | None:
    """A smaller rendition of the asset's artwork link, for lists."""
    art_type = asset.kind.art_type
    return art_preview_url(asset.url, art_type) if asset.url and art_type else None


def _plays_for(asset: AssetFacts, file: FileFacts | None) -> int | None:
    """Seconds a theme plays.

    That is the audio Overture holds, else the local file's, else the video's.
    """
    return asset.duration or (file.duration if file else None) or asset.youtube_duration


def asset_read(asset: Asset) -> AssetRead:
    """Map one asset row, or a blank one, to its public shape."""
    art = asset.kind is not ServerAsset.THEME
    file = local_file(asset)
    width, height = dimensions(asset)
    return AssetRead(
        kind=asset.kind,
        status=asset.status,
        needed=asset.needed,
        selected=selection(asset) is not None,
        url=asset.url,
        preview_url=_preview_url(asset),
        upload_hash=asset.upload_hash,
        source=art_source(asset) if art else None,
        poster_style=asset.poster_style,
        generated_style=asset.generated_style,
        generated_title_only=asset.generated_title_only,
        youtube_id=asset.youtube_id,
        youtube_id_source=asset.youtube_id_source,
        youtube_title=asset.youtube_title,
        youtube_duration=asset.youtube_duration,
        content_hash=asset.content_hash,
        width=width,
        height=height,
        duration=_plays_for(asset, file),
        file=AssetFileRead(
            hash=file.file_hash,
            fingerprint=file.fingerprint,
            width=file.width,
            height=file.height,
            duration=file.duration,
        )
        if file
        else None,
        deliveries=[_delivery_read(row, asset) for row in asset.deliveries],
    )


def assets_read(owner: MediaItem | MediaCollection) -> TitleAssets:
    """Map the owner's poster, background and theme, blank where it holds none."""
    return TitleAssets(
        poster=asset_read(read_asset(owner, ServerAsset.POSTER)),
        background=asset_read(read_asset(owner, ServerAsset.BACKGROUND)),
        theme=asset_read(read_asset(owner, ServerAsset.THEME)),
    )


def art_asset_summary(asset: AssetFacts) -> ArtAssetSummary:
    """The list view of the artwork *asset*, as :func:`asset_read` reads it."""
    file = local_file(asset)
    width, height = dimensions(asset)
    return ArtAssetSummary(
        status=asset.status,
        source=art_source(asset),
        width=width,
        height=height,
        file_hash=file.file_hash if file else None,
        url=asset.url,
        preview_url=_preview_url(asset),
    )


def theme_asset_summary(asset: AssetFacts) -> ThemeAssetSummary:
    """The list view of the theme *asset*, as :func:`asset_read` reads it."""
    return ThemeAssetSummary(
        status=asset.status,
        youtube_id=asset.youtube_id,
        youtube_id_source=asset.youtube_id_source,
        youtube_title=asset.youtube_title,
        duration=_plays_for(asset, local_file(asset)),
    )


def title_assets_summary(owner: HoldsAssets) -> TitleAssetsSummary:
    """The list view of a title's poster, background and theme."""
    return TitleAssetsSummary(
        poster=art_asset_summary(read_asset(owner, ServerAsset.POSTER)),
        background=art_asset_summary(read_asset(owner, ServerAsset.BACKGROUND)),
        theme=theme_asset_summary(read_asset(owner, ServerAsset.THEME)),
    )
