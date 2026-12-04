"""Keep members chosen in Overture apart from other unsynced changes.

An append sync sends a collection's members in place of the server's only when
they were chosen in Overture since the last sync. A collection still unsynced
may hold such a choice, so it keeps its members as it did.

Revision ID: e7b3c9d2f415
Revises: a4c9e1f7b362
Create Date: 2026-12-04 15:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "e7b3c9d2f415"
down_revision: str | Sequence[str] | None = "a4c9e1f7b362"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Mark the members of each unsynced collection as chosen in Overture."""
    with op.batch_alter_table("media_collections") as batch:
        batch.add_column(
            sa.Column(
                "unsynced_members",
                sa.Boolean(),
                nullable=False,
                server_default=sa.false(),
            )
        )
    op.execute("UPDATE media_collections SET unsynced_members = unsynced")
    with op.batch_alter_table("media_collections") as batch:
        batch.alter_column("unsynced_members", server_default=None)


def downgrade() -> None:
    """Drop the mark; an unsynced collection then keeps its members again."""
    with op.batch_alter_table("media_collections") as batch:
        batch.drop_column("unsynced_members")
