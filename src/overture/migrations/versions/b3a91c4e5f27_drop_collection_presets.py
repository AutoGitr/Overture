"""Drop saved collection presets.

Revision ID: b3a91c4e5f27
Revises: 7fc9ce3c2813
Create Date: 2026-11-04 18:00:00.000000

"""

from collections.abc import Sequence

from alembic import op

revision: str = "b3a91c4e5f27"
down_revision: str | Sequence[str] | None = "7fc9ce3c2813"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """New collections start from Create and Split by, so presets go."""
    op.drop_table("collection_presets")
