"""Store with each audit result what Overture needs to link to it.

An item opens under its media type, and a season under its number, so results
of audits already run take both from the item and season they name. A result
whose item is gone stays as it is, as it has no page.

Revision ID: f1b7d3e9a5c2
Revises: d6a2e8c4f017
Create Date: 2026-12-15 12:30:00.000000

"""

from collections.abc import Sequence

from alembic import op

revision: str = "f1b7d3e9a5c2"
down_revision: str | Sequence[str] | None = "d6a2e8c4f017"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("""
        UPDATE job_results SET payload = json_set(
            payload,
            '$.media_type',
            (SELECT media_type FROM media_items
             WHERE id = json_extract(payload, '$.item_id')),
            '$.season_num',
            (SELECT season_num FROM seasons
             WHERE id = json_extract(payload, '$.season_id'))
        )
        WHERE run_id IN (SELECT id FROM job_runs WHERE kind = 'audit')
    """)


def downgrade() -> None:
    op.execute("""
        UPDATE job_results
        SET payload = json_remove(payload, '$.media_type', '$.season_num')
        WHERE run_id IN (SELECT id FROM job_runs WHERE kind = 'audit')
    """)
