"""The application settings people save, and the services they reach."""

lazy import asyncio

lazy from overture.config import Settings
lazy from overture.db.models.settings import AppSettings, get_app_settings
lazy from overture.db.session import Database
lazy from overture.integrations.tmdb import TMDBClient
lazy from overture.media_servers.registry import ProviderRegistry
lazy from overture.schemas.media_server import MediaServerRead
lazy from overture.schemas.settings import (
    AppSettingsRead,
    AppSettingsUpdate,
    ConnectivityStatusResponse,
)
lazy from overture.services.collection_policy.themes import (
    collection_themes_unavailable,
)
lazy from overture.services.needs import AssetNeeds
lazy from overture.utils.errors import InvalidRequestError
lazy from overture.utils.failures import attempt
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
                )
                for provider in provider_registry.providers()
            ],
            "tmdb_configured": app_config.tmdb_configured,
            "mdblist_configured": app_config.mdblist_configured,
            "radarr_configured": app_config.radarr_configured,
            "sonarr_configured": app_config.sonarr_configured,
            "collection_themes_unavailable": collection_themes_unavailable(
                provider_registry.providers()
            ),
            "art_download_workers": app_config.ART_DOWNLOAD_WORKERS,
            "theme_download_workers": app_config.THEME_DOWNLOAD_WORKERS,
        }
    )


class SettingsService:
    """The settings people save, with what the environment and servers add."""

    def __init__(
        self,
        *,
        database: Database,
        app_config: Settings,
        provider_registry: ProviderRegistry,
        needs: AssetNeeds,
        tmdb: TMDBClient,
    ) -> None:
        self._database = database
        self._app_config = app_config
        self._providers = provider_registry
        self._needs = needs
        self._tmdb = tmdb

    async def get(self) -> AppSettingsRead:
        """Return current settings, falling back to defaults when unsaved.

        Reading does not write. Settings nobody has saved yet read as their
        defaults; the row appears when :meth:`update` saves one.
        """
        async with self._database.read_session() as db:
            return _read(await get_app_settings(db), self._app_config, self._providers)

    async def update(self, body: AppSettingsUpdate) -> AppSettingsRead:
        """Update persisted application settings.

        Only the fields the request sent are applied. The defaults and the trust
        in OvertureDB's No theme flag decide which assets are wanted, so those
        are recorded again.
        """
        async with self._database.write_session() as db:
            settings_row = await get_app_settings(db)
            settings_row.sqlmodel_update(body.model_dump(exclude_unset=True))

            if settings_row.min_duration_seconds > settings_row.max_duration_seconds:
                raise InvalidRequestError(
                    "min_duration_seconds must be less than or equal to "
                    "max_duration_seconds",
                )

            settings_row.updated_at = utc_now()
            db.add(settings_row)

        await self._needs.apply_all()
        return _read(settings_row, self._app_config, self._providers)

    async def connectivity(self) -> ConnectivityStatusResponse:
        """Ask every external service whether it answers.

        Each server's answer is recorded in its health, which tells clients.
        """
        tmdb, *servers = await asyncio.gather(
            attempt("The TMDB connectivity check", self._tmdb.test_connection()),
            *(
                attempt(
                    f"The {provider.server.title} connectivity check",
                    provider.test_connection(),
                )
                for provider in self._providers.providers()
            ),
        )
        return ConnectivityStatusResponse(
            media_server=bool(servers) and all(answer is True for answer in servers),
            tmdb=tmdb is True,
        )
