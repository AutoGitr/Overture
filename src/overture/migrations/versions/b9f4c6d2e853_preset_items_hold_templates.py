"""Keep a preset item's sort title and summary as templates only.

A published item could give either as plain text beside its template. The text
becomes the template that keeps it, so an item saved earlier is still compared
with the one OvertureDB publishes now.

Revision ID: b9f4c6d2e853
Revises: a6d9e3b7c241
Create Date: 2026-12-28 21:00:00.000000

"""

import json
from collections.abc import Sequence

from alembic import op

revision: str = "b9f4c6d2e853"
down_revision: str | Sequence[str] | None = "a6d9e3b7c241"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    conn = op.get_bind()
    rows = conn.exec_driver_sql("SELECT id, definition FROM preset_uses").all()
    for use_id, stored in rows:
        item = json.loads(stored)
        for field in ("sort_title", "summary"):
            text = item.pop(field, None)
            if text and not item.get(f"{field}_format"):
                literal = text.replace("{", "{{").replace("}", "}}")
                item[f"{field}_format"] = literal
        conn.exec_driver_sql(
            "UPDATE preset_uses SET definition = ? WHERE id = ?",
            (json.dumps(item), use_id),
        )
