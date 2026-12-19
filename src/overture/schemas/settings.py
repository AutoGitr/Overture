"""Settings REST and WebSocket schemas."""

lazy from datetime import datetime
lazy from typing import Self

lazy from pydantic import Field, model_validator
lazy from sqlmodel._compat import (  # ruff: ignore[import-private-name] -- SQLModel exports its config type nowhere else
    SQLModelConfig,
)

lazy from overture.db.models.settings import AppSettingsBase
lazy from overture.domain import (
    ArtLanguageFilter,
    ArtStyle,
    AspectRatioTolerance,
    AutoAdvance,
    AutoArtSource,
    AutoUnmonitor,
    CollectionFiltering,
    CollectionMode,
    CollectionOrder,
    CollectionPosterStyle,
    SyncMode,
    Workflow,
)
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
    #: A configured media server has collections Overture can manage.
    collections_supported: bool = False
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


class AppSettingsUpdate(StrictBaseModel):
    """Schema for updating settings.

    Every field of :class:`AppSettingsBase` is here as optional: only the ones
    a request actually sends are applied, which is what
    ``model_dump(exclude_unset=True)`` gives the service. Each field takes its
    range from the persisted model below, so the schema states it, and a test
    keeps the two field lists equal.
    """

    collection_sync_mode: SyncMode | None = None
    collection_mode_default: CollectionMode | None = None
    collection_order_default: CollectionOrder | None = None
    collection_filtering_default: CollectionFiltering | None = None
    collection_visible_home: bool | None = None
    collection_visible_shared: bool | None = None
    collection_visible_library: bool | None = None
    collection_minimum_items: int | None = None
    collection_delete_below_minimum: bool | None = None
    collection_auto_art: list[AutoArtSource] | None = None
    collection_generated_style: ArtStyle | None = None
    collection_generated_title_only: bool | None = None
    collection_overturedb_posters: list[CollectionPosterStyle] | None = None
    collection_backgrounds: bool | None = None
    collection_themes: bool | None = None
    collection_auto_match_theme: bool | None = None
    collection_sort_title_format: str | None = None
    collection_summary_format: str | None = None
    collection_delete_when_inactive: bool | None = None
    collection_request_missing: bool | None = None
    collection_import_unmanaged: bool | None = None
    overturedb_no_theme: bool | None = None
    overturedb_browse: bool | None = None
    tmdb_region: str | None = None
    radarr_quality_profile_id: int | None = None
    radarr_search: bool | None = None
    sonarr_quality_profile_id: int | None = None
    sonarr_search: bool | None = None
    auto_match_art: bool | None = None
    auto_search_themes: bool | None = None
    workflow: Workflow | None = None
    theme_search_format: str | None = None
    min_duration_seconds: int | None = None
    max_duration_seconds: int | None = None
    normalize_theme_loudness: bool | None = None
    skip_media_server_tmdb_urls: bool | None = None
    disable_media_server_art: bool | None = None
    mediux_art: bool | None = None
    aspect_ratio_tolerance: AspectRatioTolerance | None = None
    art_language_filter: ArtLanguageFilter | None = None
    auto_advance: AutoAdvance | None = None
    auto_advance_skip_completed: bool | None = None
    auto_unmonitor: AutoUnmonitor | None = None

    @model_validator(mode="after")
    def validate_against_persisted_fields(self) -> Self:
        """Reject values the persisted model's own validators would not accept.

        Rules that span fields need the saved values too, so the service
        checks those.

        Returns:
            The validated update.
        """
        AppSettingsBase.model_validate(self.model_dump(exclude_none=True))
        return self


# Each setting's range is declared once, on the persisted model.
for _name, _field in AppSettingsBase.model_fields.items():
    AppSettingsUpdate.model_fields[_name].metadata = list(_field.metadata)
AppSettingsUpdate.model_rebuild(force=True)
