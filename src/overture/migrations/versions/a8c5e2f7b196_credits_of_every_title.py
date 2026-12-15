"""Store the version every title's credits were read at, not only a movie's.

Jellyfin and Emby list titles without the people credited in them, which a
sync then reads for each title whose version differs. The versions stored so
far were read for directors alone, so they are forgotten: the next sync reads
every title's credits.

Revision ID: a8c5e2f7b196
Revises: f1b7d3e9a5c2
Create Date: 2026-12-15 18:00:00.000000

"""

from collections.abc import Sequence

from alembic import op

revision: str = "a8c5e2f7b196"
down_revision: str | Sequence[str] | None = "f1b7d3e9a5c2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _rename(column: str, to: str) -> None:
    op.execute(f"ALTER TABLE media_item_copies RENAME COLUMN {column} TO {to}")


def upgrade() -> None:
    _rename("director_etag", "credits_etag")
    op.execute("UPDATE media_item_copies SET credits_etag = NULL")


def downgrade() -> None:
    _rename("credits_etag", "director_etag")
    # A show's version is none of a movie's directors'.
    op.execute(
        "UPDATE media_item_copies SET director_etag = NULL WHERE media_type = 'show'"
    )
