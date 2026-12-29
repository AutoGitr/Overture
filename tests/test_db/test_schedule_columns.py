"""Closed-vocabulary columns."""

lazy from datetime import UTC, datetime
lazy from typing import cast

lazy import pytest

lazy from overture.db.models.saved_schedule import SavedSchedule
lazy from overture.domain import ScheduleKind


def test_constructing_a_row_with_an_unknown_enum_value_fails_immediately() -> None:
    """A typo in a closed-vocabulary column must not reach the database."""
    with pytest.raises(ValueError, match="not a valid ScheduleKind"):
        SavedSchedule(
            kind=cast("ScheduleKind", "unsupported"),
            name="Nightly",
            cron_expression="0 3 * * *",
            created_at=datetime(2026, 1, 1, tzinfo=UTC),
            updated_at=datetime(2026, 1, 1, tzinfo=UTC),
        )
