"""Runs, their log lines and notification rules hold only known kinds and outcomes.

A row naming a kind or outcome Overture does not know cannot be read: a run of
an unknown kind is never shown or replaced, and a log line's entry fails to
load. Such runs go with their log and findings, and such lines and rules go.

Revision ID: f9c2a7d4b318
Revises: d4e8b2c7a913
Create Date: 2026-12-02 12:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from overture.migrations.sqltypes import auto_string

revision: str = "f9c2a7d4b318"
down_revision: str | Sequence[str] | None = "d4e8b2c7a913"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_KINDS = (
    "sync",
    "bulk_art",
    "bulk_theme",
    "asset_scan",
    "server_audit",
    "server_audit_fix",
    "catalog_sync",
    "backup",
    "download",
)
_OUTCOMES = (
    "Started",
    "Added",
    "Updated",
    "Unchanged",
    "Removed",
    "Queued",
    "Downloaded",
    "Adopted",
    "Matched",
    "Mismatch",
    "Checked",
    "No match",
    "Skipped",
    "Error",
)
#: Each column, the enum its type is named after, and the values it admits.
_COLUMNS = (
    ("job_runs", "kind", "jobkind", _KINDS),
    ("job_log_lines", "outcome", "joboutcome", _OUTCOMES),
    ("notification_rules", "kind", "jobkind", _KINDS),
)


def _known(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(f"'{value}'" for value in values)})"


def upgrade() -> None:
    """Drop unreadable rows, then admit only each enum's values."""
    unknown_runs = f"SELECT id FROM job_runs WHERE NOT {_known('kind', _KINDS)}"  # ruff: ignore[suspicious-sql-string-construction] -- fixed values
    for table in ("job_log_lines", "job_results"):
        op.execute(f"DELETE FROM {table} WHERE run_id IN ({unknown_runs})")  # ruff: ignore[suspicious-sql-string-construction] -- fixed table names
    for table, column, _, values in _COLUMNS:
        op.execute(f"DELETE FROM {table} WHERE NOT {_known(column, values)}")  # ruff: ignore[suspicious-sql-string-construction] -- fixed table and column names
    for table, column, name, values in _COLUMNS:
        with op.batch_alter_table(table) as batch:
            batch.alter_column(
                column,
                type_=sa.Enum(*values, name=name, native_enum=False),
                existing_type=auto_string(),
                existing_nullable=False,
            )
            batch.create_check_constraint(
                f"ck_{table}_{column}", _known(column, values)
            )


def downgrade() -> None:
    """Return each column to plain text; the dropped rows were unreadable."""
    for table, column, name, values in _COLUMNS:
        with op.batch_alter_table(table) as batch:
            batch.drop_constraint(f"ck_{table}_{column}", type_="check")
            batch.alter_column(
                column,
                type_=auto_string(),
                existing_type=sa.Enum(*values, name=name, native_enum=False),
                existing_nullable=False,
            )
