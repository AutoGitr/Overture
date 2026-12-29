"""Store a run's kind, status and error once, at the top of its summary.

``event`` repeated the kind and status, and the summary held them one level
down, with the error in an object of its own.

Revision ID: f5a8c2d6b917
Revises: e4c9b7a1d635
Create Date: 2026-12-27 23:30:00.000000

"""

from collections.abc import Sequence

from alembic import op

revision: str = "f5a8c2d6b917"
down_revision: str | Sequence[str] | None = "e4c9b7a1d635"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        UPDATE job_runs SET summary = json_set(
            json_remove(summary, '$.job'),
            '$.kind', kind,
            '$.status', json_extract(summary, '$.job.status'),
            '$.error', json_extract(summary, '$.job.error.message')
        )
        """
    )
    with op.batch_alter_table("job_runs") as batch:
        batch.drop_column("event")
