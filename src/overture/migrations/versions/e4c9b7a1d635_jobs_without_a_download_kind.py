"""Leave downloads out of the kinds of job a run or a notification rule can have.

No row names them: a download never was a run, and no rule was accepted for it.

Revision ID: e4c9b7a1d635
Revises: d7a2e5c8f314
Create Date: 2026-12-27 18:00:00.000000

"""

from collections.abc import Sequence

from alembic import op

revision: str = "e4c9b7a1d635"
down_revision: str | Sequence[str] | None = "d7a2e5c8f314"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_KINDS = (
    "sync",
    "assets_art",
    "assets_themes",
    "renamer",
    "audit",
    "audit_fix",
    "catalog_sync",
    "backup",
)


def _allow(kinds: Sequence[str]) -> None:
    allowed = ", ".join(f"'{kind}'" for kind in kinds)
    for table in ("job_runs", "notification_rules"):
        name = op.f(f"ck_{table}_kind")
        with op.batch_alter_table(table) as batch:
            batch.drop_constraint(name, type_="check")
            batch.create_check_constraint(name, f"kind IN ({allowed})")


def upgrade() -> None:
    _allow(_KINDS)
