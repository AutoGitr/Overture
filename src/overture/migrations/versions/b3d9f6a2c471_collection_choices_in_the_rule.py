"""Keep a collection's templates and active dates in its rule alone.

Both the collection and its rule held them, the collection's winning where it
had one. Its templates and dates move to the rule, where the group's and the
global defaults are inherited from; a collection Overture does not manage has
none, as its sort title and summary are the server's.

Revision ID: b3d9f6a2c471
Revises: a8c5e2f7b196
Create Date: 2026-12-15 20:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from overture.migrations.sqltypes import auto_string

revision: str = "b3d9f6a2c471"
down_revision: str | Sequence[str] | None = "a8c5e2f7b196"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("""
        UPDATE collection_rules SET
            sort_title_format = COALESCE(row.sort_title_format,
                                         collection_rules.sort_title_format),
            summary_format = COALESCE(row.summary_format,
                                      collection_rules.summary_format),
            active_start_mmdd = COALESCE(row.active_start_mmdd,
                                         collection_rules.active_start_mmdd),
            active_end_mmdd = COALESCE(row.active_end_mmdd,
                                       collection_rules.active_end_mmdd),
            delete_when_inactive = COALESCE(row.delete_when_inactive,
                                            collection_rules.delete_when_inactive)
        FROM media_collections AS row
        WHERE row.id = collection_rules.collection_id
    """)
    with op.batch_alter_table("media_collections") as batch:
        batch.drop_column("sort_title_format")
        batch.drop_column("summary_format")
        batch.drop_column("active_start_mmdd")
        batch.drop_column("active_end_mmdd")
        batch.drop_column("delete_when_inactive")


def downgrade() -> None:
    with op.batch_alter_table("media_collections") as batch:
        batch.add_column(sa.Column("sort_title_format", auto_string(), nullable=True))
        batch.add_column(sa.Column("summary_format", auto_string(), nullable=True))
        batch.add_column(sa.Column("active_start_mmdd", auto_string(), nullable=True))
        batch.add_column(sa.Column("active_end_mmdd", auto_string(), nullable=True))
        batch.add_column(sa.Column("delete_when_inactive", sa.Boolean(), nullable=True))
    op.execute("""
        UPDATE media_collections SET
            sort_title_format = rule.sort_title_format,
            summary_format = rule.summary_format,
            active_start_mmdd = rule.active_start_mmdd,
            active_end_mmdd = rule.active_end_mmdd,
            delete_when_inactive = rule.delete_when_inactive
        FROM collection_rules AS rule
        WHERE rule.collection_id = media_collections.id
    """)
    # Without a rule, the server's own text is the template, its braces quoted.
    op.execute("""
        UPDATE media_collections SET
            sort_title_format =
                REPLACE(REPLACE(sort_title, '{', '{{'), '}', '}}'),
            summary_format = REPLACE(REPLACE(summary, '{', '{{'), '}', '}}')
        WHERE id NOT IN (SELECT collection_id FROM collection_rules)
    """)
