"""Coverage for the application settings route-facing service."""

lazy from unittest.mock import AsyncMock

lazy import pytest
lazy from pydantic import SecretStr
lazy from sqlmodel.ext.asyncio.session import AsyncSession

lazy from overture.config import Settings
lazy from overture.db.models.settings import AppSettings
lazy from overture.db.session import Database
lazy from overture.domain import (
    ArtLanguageFilter,
    ArtStyle,
    AspectRatioTolerance,
    AutoAdvance,
    AutoUnmonitor,
    ServerType,
    Workflow,
)
lazy from overture.integrations.tmdb import TMDBClient
lazy from overture.media_servers.registry import ProviderRegistry
lazy from overture.schemas.settings import AppSettingsUpdate, ConnectivityStatusResponse
lazy from overture.services.needs import AssetNeeds
lazy from overture.services.settings import SettingsService
lazy from overture.utils.errors import InvalidRequestError
lazy from tests.helpers.media_servers import attached_registry, configure
lazy from tests.helpers.runtime_helpers import (
    database_for,
    one_session,
)


def settings_service(
    database: Database, app_config: Settings, registry: ProviderRegistry | None = None
) -> SettingsService:
    """The settings service over *database*, with the configured servers."""
    registry = registry or attached_registry(app_config)
    return SettingsService(
        database=database,
        app_config=app_config,
        provider_registry=registry,
        needs=AssetNeeds(database=database, provider_registry=registry),
        tmdb=TMDBClient(app_config=app_config),
    )


async def test_get_settings_creates_default_row(
    db_session: AsyncSession, *, app_config: Settings
) -> None:
    result = await settings_service(
        database_for(one_session(db_session)), app_config
    ).get()

    assert result.auto_match_art is False
    assert result.workflow is Workflow.ART_AND_THEMES
    assert result.theme_search_format == "{title} {year} main theme music"
    assert (result.min_duration_seconds, result.max_duration_seconds) == (20, 600)
    # No TMDB key configured in the test environment, so the default stays False.
    assert result.skip_media_server_tmdb_urls is False
    assert result.auto_advance is AutoAdvance.SLOTS_AND_ITEMS
    assert result.auto_unmonitor is AutoUnmonitor.ART_AND_THEME
    assert result.auto_advance_skip_completed is True
    assert (
        result.collection_minimum_items,
        result.collection_delete_below_minimum,
        result.collection_auto_art,
        result.collection_generated_style,
        result.collection_backgrounds,
        result.collection_themes,
        result.collection_delete_when_inactive,
    ) == (2, True, [], ArtStyle.DARK, True, True, True)
    assert (result.radarr_search, result.sonarr_search) == (False, False)


async def test_update_settings_creates_row_when_absent_and_applies_all_fields(
    db_session: AsyncSession, *, app_config: Settings
) -> None:
    database = database_for(one_session(db_session))
    body = AppSettingsUpdate(
        auto_match_art=True,
        workflow=Workflow.THEMES,
        theme_search_format="{title} theme",
        min_duration_seconds=10,
        max_duration_seconds=60,
        skip_media_server_tmdb_urls=True,
        disable_media_server_art=True,
        aspect_ratio_tolerance=AspectRatioTolerance.LENIENT,
        art_language_filter=ArtLanguageFilter.ALL,
        auto_advance=AutoAdvance.SLOTS,
        auto_unmonitor=AutoUnmonitor.ART,
        auto_advance_skip_completed=False,
    )

    result = await settings_service(database, app_config).update(body)

    assert result.auto_match_art is True
    assert result.workflow == "themes"
    assert result.theme_search_format == "{title} theme"
    assert result.min_duration_seconds == 10
    assert result.max_duration_seconds == 60
    assert result.skip_media_server_tmdb_urls is True
    assert result.disable_media_server_art is True
    assert result.aspect_ratio_tolerance == "lenient"
    assert result.art_language_filter == "all"
    assert result.auto_advance is AutoAdvance.SLOTS
    assert result.auto_unmonitor == "art"
    assert result.auto_advance_skip_completed is False
    assert result.updated_at is not None


async def test_null_clears_a_choice_and_an_unsent_field_keeps_its_value(
    db_session: AsyncSession, *, app_config: Settings
) -> None:
    service = settings_service(database_for(one_session(db_session)), app_config)
    await service.update(
        AppSettingsUpdate(radarr_quality_profile_id=4, sonarr_quality_profile_id=5)
    )

    result = await service.update(AppSettingsUpdate(radarr_quality_profile_id=None))

    assert result.radarr_quality_profile_id is None
    assert result.sonarr_quality_profile_id == 5


@pytest.mark.parametrize(
    "update",
    [
        AppSettingsUpdate(min_duration_seconds=90),
        AppSettingsUpdate(min_duration_seconds=300, max_duration_seconds=30),
    ],
)
async def test_update_settings_rejects_min_greater_than_max_duration(
    db_session: AsyncSession,
    update: AppSettingsUpdate,
    *,
    app_config: Settings,
) -> None:
    # The range spans two fields, so it is checked against the saved values
    # merged with the update, whether one or both bounds are sent.
    database = database_for(one_session(db_session))
    await settings_service(database, app_config).update(
        AppSettingsUpdate(min_duration_seconds=30, max_duration_seconds=60)
    )

    with pytest.raises(InvalidRequestError) as exc_info:
        await settings_service(database, app_config).update(update)

    assert "min_duration_seconds" in str(exc_info.value)


@pytest.mark.parametrize("saved", [False, True])
async def test_settings_mapping_includes_environment_fields(
    db_session: AsyncSession, app_config: Settings, saved: bool
) -> None:
    configure(app_config, type=ServerType.JELLYFIN)
    app_config.TMDB_READ_ACCESS_TOKEN = SecretStr("test-key")
    app_config.ART_DOWNLOAD_WORKERS = 3
    app_config.THEME_DOWNLOAD_WORKERS = 2
    if saved:
        db_session.add(AppSettings(id=1))
        await db_session.commit()
    result = await settings_service(
        database_for(one_session(db_session)), app_config
    ).get()
    assert [(server.id, server.type) for server in result.media_servers] == [
        (1, "jellyfin")
    ]
    assert result.tmdb_configured is True
    assert result.collection_themes_unavailable == (
        "Set MEDIA_SERVER_JELLYFIN_COLLECTIONS_PATH to store collection themes"
    )
    assert (result.art_download_workers, result.theme_download_workers) == (3, 2)


async def test_connectivity_reports_the_media_servers_and_tmdb_apart(
    monkeypatch: pytest.MonkeyPatch, *, app_config: Settings, database: Database
) -> None:
    configure(app_config, type=ServerType.EMBY)
    registry = attached_registry(app_config)
    [provider] = registry.providers()
    monkeypatch.setattr(provider, "test_connection", AsyncMock(return_value=True))
    service = settings_service(database, app_config, registry)

    assert await service.connectivity() == ConnectivityStatusResponse(
        media_server=True, tmdb=False
    )
