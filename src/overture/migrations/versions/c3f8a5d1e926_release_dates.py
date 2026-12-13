"""Store a title's release and a show's last airing as calendar dates.

Both were stored as the text their source wrote: a day from Plex and TMDB, the
first ten characters of a timestamp from Jellyfin and Emby. Each value becomes
the day it names, as the app now reads one; text that names no day becomes null.

Revision ID: c3f8a5d1e926
Revises: e7b3c9d2f415
Create Date: 2026-12-04 18:00:00.000000

"""

from collections.abc import Sequence
from datetime import date

import sqlalchemy as sa
from alembic import op

from overture.migrations.sqltypes import auto_string

revision: str = "c3f8a5d1e926"
down_revision: str | Sequence[str] | None = "e7b3c9d2f415"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


#: The columns that hold a day.
_COLUMNS = ("release_date", "last_aired")


def _day(text: str) -> str | None:
    try:
        return date.fromisoformat(text[:10]).isoformat()
    except ValueError:
        return None


def upgrade() -> None:
    """Type the columns as dates, then write each value as its day.

    The table copy casts the old text, and SQLite reads a date type as numeric,
    so it would keep only the year: each day is read first and written after.
    """
    connection = op.get_bind()
    days = {
        column: connection.execute(
            sa.text(
                f"SELECT id, {column} FROM media_items "  # ruff: ignore[suspicious-sql-string-construction] -- a column of _COLUMNS
                f"WHERE {column} IS NOT NULL"
            )
        ).all()
        for column in _COLUMNS
    }
    with op.batch_alter_table("media_items") as batch:
        for column in _COLUMNS:
            batch.alter_column(column, existing_type=auto_string(), type_=sa.Date())
    for column, rows in days.items():
        for item_id, text in rows:
            connection.execute(
                sa.text(f"UPDATE media_items SET {column} = :day WHERE id = :id"),  # ruff: ignore[suspicious-sql-string-construction] -- a column of _COLUMNS
                {"day": _day(text), "id": item_id},
            )


def downgrade() -> None:
    """Type the columns as text again; each day keeps its ISO text."""
    with op.batch_alter_table("media_items") as batch:
        for column in _COLUMNS:
            batch.alter_column(column, existing_type=sa.Date(), type_=auto_string())
