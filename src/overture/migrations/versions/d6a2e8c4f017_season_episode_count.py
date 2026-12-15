"""Name a season's episode count for what it counts.

The media servers report how many episodes of a season they hold, not how
many files.

Revision ID: d6a2e8c4f017
Revises: c3f7a1e9d264
Create Date: 2026-12-15 12:00:00.000000

"""

from collections.abc import Sequence

from alembic import op

revision: str = "d6a2e8c4f017"
down_revision: str | Sequence[str] | None = "c3f7a1e9d264"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _rename(column: str, to: str, *, indexed: str, as_: str) -> None:
    """Rename *column* in place, and the indexes that name it after *indexed*."""
    keys = {
        "ix_seasons_item": ["media_item_id"],
        "ix_seasons_item_number": ["media_item_id", "season_num"],
    }
    for index in keys:
        op.drop_index(f"{index}_{indexed}", table_name="seasons")
    op.execute(f"ALTER TABLE seasons RENAME COLUMN {column} TO {to}")
    for index, columns in keys.items():
        op.create_index(f"{index}_{as_}", "seasons", [*columns, to])


def upgrade() -> None:
    _rename("file_count", "episode_count", indexed="files", as_="episodes")


def downgrade() -> None:
    _rename("episode_count", "file_count", indexed="episodes", as_="files")
