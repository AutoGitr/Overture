"""Drop when a sync listed a collection and when a set last ran.

Every stored collection is one a sync listed or Overture made, and nothing
reads when a group's set last ran.

Revision ID: c3f8b1d6e492
Revises: b6e3f9a1d528
Create Date: 2026-12-26 12:00:00.000000

"""

from collections.abc import Sequence

from alembic import op

revision: str = "c3f8b1d6e492"
down_revision: str | Sequence[str] | None = "b6e3f9a1d528"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("media_collections") as batch:
        batch.drop_column("last_synced_at")
    with op.batch_alter_table("collection_groups") as batch:
        batch.drop_column("generated_at")
