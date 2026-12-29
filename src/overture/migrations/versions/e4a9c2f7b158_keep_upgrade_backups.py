"""Keep the backups taken before the most recent upgrades.

A backup schedule's retention gains ``upgrades``. A stored payload carries
only the fields it set, so existing schedules take its default as they are.

Revision ID: e4a9c2f7b158
Revises: b8d4f2a6c193
Create Date: 2026-12-10 21:00:00.000000

"""

from collections.abc import Sequence

revision: str = "e4a9c2f7b158"
down_revision: str | Sequence[str] | None = "b8d4f2a6c193"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Change nothing: a schedule without the count keeps its default."""
