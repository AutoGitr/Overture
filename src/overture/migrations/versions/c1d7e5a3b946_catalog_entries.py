"""Keep each catalog entry as OvertureDB publishes it.

One table holds the movies, shows and collections, each as its whole entry
beside the identifiers it is looked up by.

Revision ID: c1d7e5a3b946
Revises: b9f4c6d2e853
Create Date: 2026-12-28 22:00:00.000000

"""

from collections import defaultdict
from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa
from alembic import op

revision: str = "c1d7e5a3b946"
down_revision: str | Sequence[str] | None = "b9f4c6d2e853"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_IDS = ("tmdb_id", "tvdb_id", "imdb_id")
_THEMES = ("background_url", "youtube_id_overturedb", "youtube_id_themerrdb")


def upgrade() -> None:
    table = op.create_table(
        "catalog_entries",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("media_type", sa.String(10), nullable=False),
        sa.Column("tmdb_id", sa.Integer()),
        sa.Column("tvdb_id", sa.Integer()),
        sa.Column("imdb_id", sa.String()),
        sa.Column("entry", sa.JSON(), nullable=False),
        sa.CheckConstraint(
            "media_type IN ('movie', 'show', 'collection')",
            name="ck_catalog_entries_media_type",
        ),
        sa.CheckConstraint(
            "json_valid(entry) AND json_type(entry) != 'null'",
            name="ck_catalog_entries_entry_json",
        ),
    )
    for name in _IDS:
        op.create_index(
            f"ix_catalog_entries_{name.removesuffix('_id')}",
            "catalog_entries",
            ["media_type", name],
        )
    conn = op.get_bind()
    seasons: defaultdict[int, list[dict[str, Any]]] = defaultdict(list)
    for row in conn.exec_driver_sql(
        "SELECT catalog_item_id, season_num, poster_url FROM catalog_item_seasons "
        "WHERE poster_url IS NOT NULL ORDER BY season_num"
    ).mappings():
        seasons[row["catalog_item_id"]].append(
            {"season_num": row["season_num"], "poster_url": row["poster_url"]}
        )
    entries: list[dict[str, Any]] = []
    for row in conn.exec_driver_sql("SELECT * FROM catalog_items").mappings():
        entry = {
            "media_type": row["media_type"],
            "title": row["title"] or "",
            **{name: row[name] for name in ("year", *_IDS, "poster_url", *_THEMES)},
        }
        if row["media_type"] == "show":
            entry["seasons"] = seasons[row["id"]]
        entries.append(entry | ({"no_theme": True} if row["no_theme"] else {}))
    for row in conn.exec_driver_sql("SELECT * FROM catalog_collections").mappings():
        fields = (
            "title",
            "tmdb_id",
            "poster_url_individual",
            "poster_url_matte",
            "poster_url_overlay",
            *_THEMES,
        )
        entry = {"media_type": "collection", **{name: row[name] for name in fields}}
        entries.append(entry | ({"no_theme": True} if row["no_theme"] else {}))
    op.bulk_insert(
        table,
        [
            {
                "media_type": entry["media_type"],
                **{name: entry.get(name) for name in _IDS},
                "entry": entry,
            }
            for entry in entries
        ],
    )
    op.drop_table("catalog_item_seasons")
    op.drop_table("catalog_items")
    op.drop_table("catalog_collections")
