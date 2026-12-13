"""Application settings route-facing service operations."""

lazy from overture.config import Settings
lazy from overture.db.models.settings import AppSettings, get_app_settings
lazy from overture.db.session import Database
lazy from overture.media_servers.registry import ProviderRegistry
lazy from overture.schemas.media_server import MediaServerRead
lazy from overture.schemas.settings import AppSettingsRead, AppSettingsUpdate
lazy from overture.services.downloads.collection_theme import (
    collection_themes_unavailable,
)
lazy from overture.services.needs import AssetNeeds
lazy from overture.utils.errors import InvalidRequestError
lazy from overture.utils.time import utc_now


def _read(
    settings_row: AppSettings,
    app_config: Settings,
    provider_registry: ProviderRegistry,
) -> AppSettingsRead:
    """Return the saved settings with the environment-derived extras."""
    return AppSettingsRead.model_validate(settings_row).model_copy(
        update={
            "media_servers": [
                MediaServerRead(
                    id=provider.server_id,
                    title=provider.server.title,
                    type=provider.server_type,
                    collections=provider.collections is not None,
                )
                for provider in provider_registry.providers()
            ],
            "tmdb_configured": app_config.tmdb_configured,
            "mdblist_configured": app_config.mdblist_configured,
            "radarr_configured": app_config.radarr_configured,
            "sonarr_configured": app_config.sonarr_configured,
            "collections_supported": provider_registry.collections_supported,
            "collection_themes_unavailable": collection_themes_unavailable(
                provider_registry.collection_providers()
            ),
            "art_download_workers": app_config.ART_DOWNLOAD_WORKERS,
            "theme_download_workers": app_config.THEME_DOWNLOAD_WORKERS,
        }
    )


async def get_settings(
    *,
    database: Database,
    app_config: Settings,
    provider_registry: ProviderRegistry,
) -> AppSettingsRead:
    """Return current settings, falling back to defaults when unsaved.

    Reading does not write. Settings nobody has saved yet read as their
    defaults; the row appears when :func:`update_settings` saves one.
    """
    async with database.read_session() as db:
        return _read(await get_app_settings(db), app_config, provider_registry)


async def update_settings(
    body: AppSettingsUpdate,
    *,
    app_config: Settings,
    database: Database,
    provider_registry: ProviderRegistry,
    needs: AssetNeeds,
) -> AppSettingsRead:
    """Update persisted application settings.

    Only the fields the request actually sent are applied; the schema has
    already checked every value against the persisted model's ranges. The
    defaults and the trust in OvertureDB's No theme flag decide which assets
    are wanted, so those are recorded again.
    """
    async with database.write_session() as db:
        settings_row = await get_app_settings(db)
        settings_row.sqlmodel_update(
            body.model_dump(exclude_unset=True, exclude_none=True)
        )

        if settings_row.min_duration_seconds > settings_row.max_duration_seconds:
            raise InvalidRequestError(
                "min_duration_seconds must be less than or equal to "
                "max_duration_seconds",
            )

        settings_row.updated_at = utc_now()
        db.add(settings_row)

    await needs.apply_all()
    return _read(settings_row, app_config, provider_registry)
