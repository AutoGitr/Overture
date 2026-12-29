"""Drop indexes whose columns lead a unique constraint or a wider index.

A title's copies keep theirs, made again so that it is the table's newest: SQLite
takes the newest of the indexes it finds equally good, and the library's index
reads every copy in the library to find those of one title.

Revision ID: d2e8f6b4c057
Revises: c1d7e5a3b946
Create Date: 2026-12-29 03:00:00.000000

"""

from collections.abc import Sequence

from alembic import op

revision: str = "d2e8f6b4c057"
down_revision: str | Sequence[str] | None = "c1d7e5a3b946"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

#: The table and column each index covers alone.
_INDEXES = (
    ("asset_deliveries", "asset_id"),
    ("assets", "collection_id"),
    ("assets", "media_item_id"),
    ("assets", "season_id"),
    ("collection_libraries", "collection_id"),
    ("media_items", "media_type"),
    ("saved_schedules", "enabled"),
    ("saved_schedules", "kind"),
    ("seasons", "media_item_id"),
)


def upgrade() -> None:
    for table, column in _INDEXES:
        op.drop_index(f"ix_{table}_{column}", table_name=table)
    copies = "ix_media_item_copies_media_item_id"
    op.drop_index(copies, table_name="media_item_copies")
    op.create_index(copies, "media_item_copies", ["media_item_id"])
