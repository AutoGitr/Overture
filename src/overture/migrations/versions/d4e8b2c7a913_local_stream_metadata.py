"""Local stream-metadata terms and media-item technical flags.

Revision ID: d4e8b2c7a913
Revises: c2e7a4f9d816
Create Date: 2026-11-29 16:50:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "d4e8b2c7a913"
down_revision: str | Sequence[str] | None = "c2e7a4f9d816"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_BEFORE_KINDS = (
    "genre",
    "actor",
    "director",
    "writer",
    "producer",
    "country",
    "label",
    "tmdb_keyword",
    "company",
    "network",
    "streaming",
    "origin_country",
    "resolution",
)
_NEW_KINDS = (
    "audio_language",
    "subtitle_language",
    "video_codec",
    "audio_codec",
    "subtitle_codec",
    "audio_layout",
)
_ALL_KINDS = (*_BEFORE_KINDS, *_NEW_KINDS)

_BEFORE_MOVIE_FIELDS = (
    "media_type = 'movie' OR (tmdb_collection_id IS NULL AND edition IS NULL"
    " AND versions IS NULL)"
)
_AFTER_MOVIE_FIELDS = (
    "media_type = 'movie' OR (tmdb_collection_id IS NULL AND edition IS NULL"
    " AND versions IS NULL AND file_size_bytes IS NULL AND bitrate_kbps IS NULL)"
)
_MEDIA_COLUMNS: tuple[tuple[str, sa.Column[object]], ...] = (
    ("hdr", sa.Column("hdr", sa.Boolean(), nullable=True)),
    ("dolby_vision", sa.Column("dolby_vision", sa.Boolean(), nullable=True)),
    ("hdr10_plus", sa.Column("hdr10_plus", sa.Boolean(), nullable=True)),
    ("atmos", sa.Column("atmos", sa.Boolean(), nullable=True)),
    ("file_size_bytes", sa.Column("file_size_bytes", sa.Integer(), nullable=True)),
    ("bitrate_kbps", sa.Column("bitrate_kbps", sa.Integer(), nullable=True)),
)


def _enum(values: tuple[str, ...]) -> sa.Enum:
    return sa.Enum(*values, name="termkind", native_enum=False)


def _retype_terms(values: tuple[str, ...], before: tuple[str, ...]) -> None:
    """Admit *values* as the kinds of terms and of their links."""
    check = f"kind IN ({', '.join(f"'{value}'" for value in values)})"
    for table, table_kwargs in (
        ("terms", {}),
        # The links are clustered by title and kind, without a rowid.
        ("media_item_terms", {"sqlite_with_rowid": False}),
    ):
        with op.batch_alter_table(table, table_kwargs=table_kwargs) as batch:
            batch.drop_constraint(f"ck_{table}_kind", type_="check")
            batch.alter_column("kind", type_=_enum(values), existing_type=_enum(before))
            batch.create_check_constraint(f"ck_{table}_kind", check)


def upgrade() -> None:
    """Add stream-metadata term kinds and scalar columns to media items."""
    _retype_terms(_ALL_KINDS, _BEFORE_KINDS)
    with op.batch_alter_table("media_items") as batch:
        batch.drop_constraint("ck_media_items_movie_fields", type_="check")
        for _, column in _MEDIA_COLUMNS:
            batch.add_column(column)
        batch.create_check_constraint(
            "ck_media_items_movie_fields", _AFTER_MOVIE_FIELDS
        )


def downgrade() -> None:
    """Remove stream-metadata term kinds and scalar columns from media items."""
    for table_name in ("media_item_terms", "terms"):
        table = sa.table(table_name, sa.column("kind"))
        op.execute(sa.delete(table).where(table.c.kind.in_(_NEW_KINDS)))
    _retype_terms(_BEFORE_KINDS, _ALL_KINDS)
    with op.batch_alter_table("media_items") as batch:
        batch.drop_constraint("ck_media_items_movie_fields", type_="check")
        for name, _ in reversed(_MEDIA_COLUMNS):
            batch.drop_column(name)
        batch.create_check_constraint(
            "ck_media_items_movie_fields", _BEFORE_MOVIE_FIELDS
        )
