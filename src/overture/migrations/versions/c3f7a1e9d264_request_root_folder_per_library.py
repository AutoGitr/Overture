"""Request missing titles into the root folder that holds their library.

Radarr and Sonarr already keep each library's titles in one of their root
folders, so requests go to that folder and the settings choosing a single one
for every library are dropped.

Revision ID: c3f7a1e9d264
Revises: e4a9c2f7b158
Create Date: 2026-12-11 12:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from overture.migrations.sqltypes import auto_string

revision: str = "c3f7a1e9d264"
down_revision: str | Sequence[str] | None = "e4a9c2f7b158"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_COLUMNS = ("radarr_root_folder", "sonarr_root_folder")


def upgrade() -> None:
    with op.batch_alter_table("app_settings") as batch:
        for column in _COLUMNS:
            batch.drop_column(column)


def downgrade() -> None:
    """Restore the settings empty: the folders chosen before are gone.

    The previous version asks for a folder before requesting again.
    """
    with op.batch_alter_table("app_settings") as batch:
        for column in _COLUMNS:
            batch.add_column(
                sa.Column(
                    column,
                    auto_string(length=500),
                    nullable=False,
                    server_default="",
                )
            )
    # The default fills the saved row; the app writes the column itself. A
    # batch rebuilds the table, so the default goes only once the row holds it.
    with op.batch_alter_table("app_settings") as batch:
        for column in _COLUMNS:
            batch.alter_column(column, server_default=None)
