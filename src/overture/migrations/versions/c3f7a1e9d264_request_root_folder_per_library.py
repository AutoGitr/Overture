"""Request missing titles into the root folder that holds their library.

Radarr and Sonarr already keep each library's titles in one of their root
folders, so requests go to that folder and the settings choosing a single one
for every library are dropped.

Revision ID: c3f7a1e9d264
Revises: e4a9c2f7b158
Create Date: 2026-12-11 12:00:00.000000

"""

from collections.abc import Sequence

from alembic import op

revision: str = "c3f7a1e9d264"
down_revision: str | Sequence[str] | None = "e4a9c2f7b158"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_COLUMNS = ("radarr_root_folder", "sonarr_root_folder")


def upgrade() -> None:
    with op.batch_alter_table("app_settings") as batch:
        for column in _COLUMNS:
            batch.drop_column(column)
