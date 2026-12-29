"""The settings and saved schedule tables, and the schemas read from them."""

lazy from typing import Any

lazy import pytest
lazy from pydantic import ValidationError

lazy from overture.db.models.settings import (
    SETTINGS_ROW_ID,
    AppSettings,
    AppSettingsBase,
)
lazy from overture.domain import (
    AspectRatioTolerance,
    Workflow,
)
lazy from overture.schemas.settings import AppSettingsRead, AppSettingsUpdate


class TestAppSettingsModel:
    def test_defaults_come_from_the_shared_field_declaration(self) -> None:
        """The table and the read schema inherit one declaration."""
        row = AppSettings()

        assert row.id == SETTINGS_ROW_ID
        assert row.workflow == Workflow.ART_AND_THEMES
        assert row.aspect_ratio_tolerance == AspectRatioTolerance.STRICT
        assert row.auto_match_art is False
        assert row.auto_advance_skip_completed is True
        assert set(AppSettingsBase.model_fields) <= set(AppSettingsRead.model_fields)

    def test_update_schema_rejects_invalid_preferences(self) -> None:
        invalid_cases: list[dict[str, Any]] = [
            {"workflow": "database"},
            {"aspect_ratio_tolerance": "medium"},
            {"art_language_filter": "sv"},
            {"min_duration_seconds": -1},
            {"max_duration_seconds": 3601},
            {"theme_search_format": ""},
            {"theme_search_format": "x" * 201},
            {"workflow": None},
            {"disable_plex_resolution_sniff": True},
            {"tmdb_region": "U1"},
        ]

        for payload in invalid_cases:
            with pytest.raises(ValidationError):
                AppSettingsUpdate(**payload)
