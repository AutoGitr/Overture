"""The settings and saved schedule tables, and the schemas read from them."""

lazy from typing import Any

lazy import pytest
lazy from pydantic import ValidationError

lazy from overture.db.models.saved_schedule import SavedSchedule
lazy from overture.db.models.settings import (
    SETTINGS_ROW_ID,
    AppSettings,
    AppSettingsBase,
)
lazy from overture.domain import (
    AspectRatioTolerance,
    ScheduleKind,
    Workflow,
)
lazy from overture.schemas.settings import AppSettingsRead, AppSettingsUpdate
lazy from overture.utils.time import utc_now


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
        assert AppSettingsBase.defaults() == {
            name: field.default for name, field in AppSettingsBase.model_fields.items()
        }

    def test_update_schema_offers_every_setting_as_optional(self) -> None:
        """A setting added to the model cannot be forgotten in the update schema."""
        update_fields = AppSettingsUpdate.model_fields
        assert set(update_fields) == set(AppSettingsBase.model_fields)
        for name, field in AppSettingsBase.model_fields.items():
            # A TypeForm is opaque to the checker; at runtime it supports ``|``.
            annotation: Any = field.annotation
            assert annotation is not None
            assert update_fields[name].annotation == annotation | None, name
            assert update_fields[name].default is None, name
            assert update_fields[name].metadata == field.metadata, name

    def test_update_schema_accepts_valid_preferences(self) -> None:
        update = AppSettingsUpdate(
            workflow=Workflow.THEMES,
            aspect_ratio_tolerance=AspectRatioTolerance.LENIENT,
        )

        assert update.workflow == "themes"
        assert update.aspect_ratio_tolerance == "lenient"

    def test_update_schema_rejects_invalid_preferences(self) -> None:
        invalid_cases: list[dict[str, Any]] = [
            {"workflow": "database"},
            {"aspect_ratio_tolerance": "medium"},
            {"tmdb_language_filter": "sv"},
            {"min_duration_seconds": -1},
            {"max_duration_seconds": 3601},
            {"theme_search_format": ""},
            {"disable_plex_resolution_sniff": True},
        ]

        for payload in invalid_cases:
            with pytest.raises(ValidationError):
                AppSettingsUpdate(**payload)


class TestSavedScheduleModel:
    def test_payload_helpers_return_dicts_only(self) -> None:
        now = utc_now()
        schedule = SavedSchedule(
            kind=ScheduleKind.CATALOG,
            name="catalog",
            cron_expression="0 0 * * *",
            created_at=now,
            updated_at=now,
        )
        schedule.payload = {"library_ids": ["1:1"]}

        assert schedule.payload == {"library_ids": ["1:1"]}

        schedule.payload = {}
        assert schedule.payload == {}
