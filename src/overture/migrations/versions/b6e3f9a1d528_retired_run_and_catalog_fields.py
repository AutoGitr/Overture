"""Drop what stored runs and catalog rows say twice or nothing reads.

A run's summary names its figures once and leaves out one it does not have, so
a figure without a value and those another field repeats go. Audit results lose
the theme's title, which nothing showed. Every catalog row was stamped with the
moment of the last OvertureDB sync, which its schedule keeps.

Revision ID: b6e3f9a1d528
Revises: a9d4c6e1f837
Create Date: 2026-12-23 12:00:00.000000

"""

import json
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "b6e3f9a1d528"
down_revision: str | Sequence[str] | None = "a9d4c6e1f837"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_RETIRED = {
    "filename",
    "issues_found",
    "log_total",
    "results_found",
    "scheduled",
    "stats",
    "total_folders",
}
_RETIRED_JOB = {"id", "target"}
_CATALOG_TABLES = ("catalog_items", "catalog_collections")


def upgrade() -> None:
    connection = op.get_bind()
    for run_id, stored in connection.execute(
        sa.text("SELECT id, summary FROM job_runs")
    ).all():
        summary = {
            key: value
            for key, value in json.loads(stored).items()
            if value is not None and key not in _RETIRED
        }
        if "job" in summary:
            summary["job"] = {
                key: value
                for key, value in summary["job"].items()
                if key not in _RETIRED_JOB
            }
        connection.execute(
            sa.text("UPDATE job_runs SET summary = :summary WHERE id = :id"),
            {"summary": json.dumps(summary), "id": run_id},
        )
    op.execute("""
        UPDATE job_results SET payload = json_remove(payload, '$.theme_title')
        WHERE run_id IN (SELECT id FROM job_runs WHERE kind = 'audit')
    """)
    for table in _CATALOG_TABLES:
        with op.batch_alter_table(table) as batch:
            batch.drop_column("catalog_synced_at")


def downgrade() -> None:
    """Restore the catalog columns, which the next OvertureDB sync fills again.

    The earlier app reads a figure a run's summary leaves out as none.
    """
    for table in _CATALOG_TABLES:
        with op.batch_alter_table(table) as batch:
            batch.add_column(sa.Column("catalog_synced_at", sa.DateTime()))
