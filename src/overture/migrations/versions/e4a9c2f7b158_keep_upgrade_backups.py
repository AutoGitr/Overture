"""Keep the backups taken before the most recent upgrades.

A backup schedule's retention gains ``upgrades``. A stored payload carries
only the fields it set, so existing schedules take its default as they are.

Revision ID: e4a9c2f7b158
Revises: b8d4f2a6c193
Create Date: 2026-12-10 21:00:00.000000

"""

import json
from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa
from alembic import op

revision: str = "e4a9c2f7b158"
down_revision: str | Sequence[str] | None = "b8d4f2a6c193"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Change nothing: a schedule without the count keeps its default."""


def downgrade() -> None:
    """Drop the count, which the previous version refuses as unknown."""
    connection = op.get_bind()
    rows = connection.execute(
        sa.text("SELECT id, payload FROM saved_schedules WHERE kind = 'backup'")
    ).all()
    for schedule_id, payload in rows:
        stored: dict[str, Any] = json.loads(payload)
        retention: dict[str, Any] | None = stored.get("retention")
        if retention is None or retention.pop("upgrades", None) is None:
            continue
        connection.execute(
            sa.text("UPDATE saved_schedules SET payload = :payload WHERE id = :id"),
            {"payload": json.dumps(stored), "id": schedule_id},
        )
