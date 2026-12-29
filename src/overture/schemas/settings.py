"""Settings REST and WebSocket schemas."""

lazy from datetime import datetime

lazy from pydantic import Field
lazy from sqlmodel._compat import (  # ruff: ignore[import-private-name] -- SQLModel exports its config type nowhere else
    SQLModelConfig,
)

lazy from overture.db.models.settings import AppSettingsBase
lazy from overture.schemas.base import StrictBaseModel
lazy from overture.schemas.media_server import MediaServerRead


class AppSettingsRead(AppSettingsBase):
    """Schema for reading settings.

    The persisted fields come from :class:`AppSettingsBase`; only the
    environment-derived extras are declared here.
    """

    model_config = SQLModelConfig(
        extra="forbid",
        from_attributes=True,
        json_schema_serialization_defaults_required=True,
    )

    updated_at: datetime | None = None
    #: The configured media servers, the lead first; none under MEDIA_SERVERS=none.
    media_servers: list[MediaServerRead] = Field(default_factory=list[MediaServerRead])
    tmdb_configured: bool = False
    mdblist_configured: bool = False
    radarr_configured: bool = False
    sonarr_configured: bool = False
    #: Why no configured server can store collection themes, when none can.
    collection_themes_unavailable: str | None = None
    art_download_workers: int = 1
    theme_download_workers: int = 1


class ConnectivityStatusResponse(StrictBaseModel):
    """Whether the configured media servers and TMDB answer."""

    #: Every configured media server answered; each one's own state arrives
    #: as a status event.
    media_server: bool
    tmdb: bool


class AppSettingsUpdate(AppSettingsBase):
    """Schema for updating settings.

    Only the settings a request sends are changed. A rule that spans settings
    needs the saved values too, so the service checks those.
    """

    model_config = SQLModelConfig(extra="forbid")
