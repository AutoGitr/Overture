"""Drop what an asset, a delivery and a server copy repeat or nobody reads.

An asset's status follows from its selection, content and deliveries, every
delivery is one the asset needs, nothing reads when a copy or a delivery was
last looked at, and a title's labels are those its server copies hold.

Revision ID: a6d9e3b7c241
Revises: f5a8c2d6b917
Create Date: 2026-12-28 12:00:00.000000

"""

from collections.abc import Sequence

from alembic import op

revision: str = "a6d9e3b7c241"
down_revision: str | Sequence[str] | None = "f5a8c2d6b917"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("DELETE FROM media_item_terms WHERE kind = 'label'")
    op.execute("DELETE FROM terms WHERE kind = 'label'")
    with op.batch_alter_table("media_item_copies") as batch:
        batch.drop_column("verified_at")
    with op.batch_alter_table("asset_deliveries") as batch:
        batch.drop_column("required")
        batch.drop_column("checked_at")
    with op.batch_alter_table("assets") as batch:
        batch.drop_index("ix_assets_kind_status")
        batch.drop_constraint("ck_assets_status", type_="check")
        batch.drop_column("status")
