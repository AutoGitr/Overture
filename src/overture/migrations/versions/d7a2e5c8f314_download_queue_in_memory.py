"""Drop the download queue's table.

The queue lives in memory: a restart always ended every download in it.

Revision ID: d7a2e5c8f314
Revises: c3f8b1d6e492
Create Date: 2026-12-27 12:00:00.000000

"""

from collections.abc import Sequence

from alembic import op

revision: str = "d7a2e5c8f314"
down_revision: str | Sequence[str] | None = "c3f8b1d6e492"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_table("download_jobs")
