"""Offer Mediux's art, and name the art language setting for all it filters.

Mediux's art is offered unless it is turned off in Settings. The language
setting kept TMDB's art alone and keeps Mediux's too, so its name no longer
says TMDB.

Revision ID: a9d4c6e1f837
Revises: c7e1a4d8b562
Create Date: 2026-12-18 18:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "a9d4c6e1f837"
down_revision: str | Sequence[str] | None = "c7e1a4d8b562"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _rename_language_filter(old: str, new: str) -> None:
    with op.batch_alter_table("app_settings") as batch:
        batch.drop_constraint(f"ck_app_settings_{old}", type_="check")
        batch.alter_column(old, new_column_name=new)
    with op.batch_alter_table("app_settings") as batch:
        batch.create_check_constraint(
            f"ck_app_settings_{new}", f"{new} IN ('en_null', 'all')"
        )


def upgrade() -> None:
    _rename_language_filter("tmdb_language_filter", "art_language_filter")
    with op.batch_alter_table("app_settings") as batch:
        batch.add_column(
            sa.Column(
                "mediux_art", sa.Boolean(), nullable=False, server_default=sa.true()
            )
        )
    # The default fills the saved row; the app writes the column itself. A
    # batch rebuilds the table, so the default goes only once the row holds it.
    with op.batch_alter_table("app_settings") as batch:
        batch.alter_column("mediux_art", server_default=None)


def downgrade() -> None:
    with op.batch_alter_table("app_settings") as batch:
        batch.drop_column("mediux_art")
    _rename_language_filter("art_language_filter", "tmdb_language_filter")
