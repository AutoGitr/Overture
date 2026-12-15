"""Have the database enforce what every row already holds.

A title and a collection always have a creation date, a download job belongs
to one title or one collection, and a job's log line names a stored server.

Revision ID: c7e1a4d8b562
Revises: b3d9f6a2c471
Create Date: 2026-12-15 20:30:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c7e1a4d8b562"
down_revision: str | Sequence[str] | None = "b3d9f6a2c471"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_OWNER = "(media_item_id IS NOT NULL) + (collection_id IS NOT NULL) = 1"
_SEASON = "season_id IS NULL OR media_item_id IS NOT NULL"
_LOG_SERVER = "fk_job_log_lines_server"


def upgrade() -> None:
    op.execute("""
        UPDATE media_items
        SET created_at = COALESCE(last_synced_at, CURRENT_TIMESTAMP)
        WHERE created_at IS NULL
    """)
    op.execute("""
        UPDATE media_collections
        SET created_at = COALESCE(last_synced_at, updated_at, CURRENT_TIMESTAMP)
        WHERE created_at IS NULL
    """)
    for table in ("media_items", "media_collections"):
        with op.batch_alter_table(table) as batch:
            batch.alter_column(
                "created_at", existing_type=sa.DateTime(), nullable=False
            )

    # A job naming no target, or two, has nowhere to put its download.
    op.execute("""
        DELETE FROM download_jobs
        WHERE (media_item_id IS NOT NULL) + (collection_id IS NOT NULL) != 1
           OR (season_id IS NOT NULL AND media_item_id IS NULL)
    """)
    with op.batch_alter_table("download_jobs") as batch:
        batch.create_check_constraint("ck_download_jobs_owner", _OWNER)
        batch.create_check_constraint("ck_download_jobs_season", _SEASON)

    op.execute("""
        UPDATE job_log_lines SET server_id = NULL
        WHERE server_id NOT IN (SELECT id FROM media_servers)
    """)
    with op.batch_alter_table("job_log_lines") as batch:
        batch.create_foreign_key(
            _LOG_SERVER, "media_servers", ["server_id"], ["id"], ondelete="SET NULL"
        )


def downgrade() -> None:
    with op.batch_alter_table("job_log_lines") as batch:
        batch.drop_constraint(_LOG_SERVER, type_="foreignkey")
    with op.batch_alter_table("download_jobs") as batch:
        batch.drop_constraint("ck_download_jobs_season", type_="check")
        batch.drop_constraint("ck_download_jobs_owner", type_="check")
    for table in ("media_collections", "media_items"):
        with op.batch_alter_table(table) as batch:
            batch.alter_column("created_at", existing_type=sa.DateTime(), nullable=True)
