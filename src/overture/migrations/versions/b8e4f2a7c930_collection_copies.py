"""Keep what each media server has of a collection apart from what was chosen.

A server's collection becomes a row of its own, ``collection_copies``, holding
the choices the server was last confirmed to have; its libraries belong to it.
Whether a server is behind follows from comparing the two, so the flags that
said so, and the copies of the choices a collection itself repeated, go.

Only what the last sync is known to have sent is recorded. Choices that follow
a group's or the settings' defaults may have changed since, so they are left
out, and Overture shows them as not confirmed until the next sync. A collection
with changes waiting has nothing confirmed.

The dates a collection and a saved filter were made and changed go too, as
nothing shows them.

Revision ID: b8e4f2a7c930
Revises: d2e8f6b4c057
Create Date: 2026-12-29 12:00:00.000000

"""

import json
from collections.abc import Sequence
from hashlib import sha256
from typing import Any

import sqlalchemy as sa
from alembic import op

revision: str = "b8e4f2a7c930"
down_revision: str | Sequence[str] | None = "d2e8f6b4c057"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

#: Media servers that evaluate no criteria of their own.
_NEVER_SMART = frozenset({"jellyfin", "emby"})

_MEDIA_TYPES = "media_type IN ('movie', 'show')"


def upgrade() -> None:
    conn = op.get_bind()
    _drop_repeated()
    parts = [
        dict(row)
        for row in conn.exec_driver_sql(
            "SELECT p.*, s.server_type, c.kind, c.title, c.summary, c.sort_title, "
            "c.order_type, c.collection_mode, c.collection_filtering, "
            "c.visible_home, c.visible_shared, c.visible_library, c.unsynced, "
            "c.updated_at, c.created_at, r.id AS rule_id, r.smart, r.item_limit, "
            "r.last_error "
            "FROM collection_libraries AS p "
            "JOIN media_servers AS s ON s.id = p.server_id "
            "JOIN media_collections AS c ON c.id = p.collection_id "
            "LEFT JOIN collection_rules AS r ON r.collection_id = c.id "
            # A copy a server holds is found before one it does not.
            "ORDER BY p.server_item_id IS NULL, r.id IS NULL, p.id"
        ).mappings()
    ]
    op.drop_table("collection_libraries")
    _create_tables()
    _store_copies(parts)
    with op.batch_alter_table("media_collections") as batch:
        batch.add_column(sa.Column("members_chosen_at", sa.DateTime()))
    op.execute(
        "UPDATE media_collections SET members_chosen_at = "
        "COALESCE(updated_at, created_at) WHERE unsynced_members"
    )
    op.execute(
        "UPDATE media_collections SET summary = NULL, sort_title = NULL "
        "WHERE id IN (SELECT collection_id FROM collection_rules)"
    )
    # The kind of a collection Overture manages follows its criteria.
    op.execute(
        "UPDATE media_collections SET kind = CASE WHEN r.smart THEN 'smart' "
        "ELSE 'regular' END FROM collection_rules AS r "
        "WHERE r.collection_id = media_collections.id AND kind != 'separator'"
    )
    with op.batch_alter_table("media_collections") as batch:
        batch.drop_constraint("ck_media_collections_collection_mode", type_="check")
        batch.drop_constraint(
            "ck_media_collections_collection_filtering", type_="check"
        )
        for column in (
            "collection_mode",
            "collection_filtering",
            "visible_home",
            "visible_shared",
            "visible_library",
            "unsynced",
            "unsynced_members",
            "created_at",
            "updated_at",
        ):
            batch.drop_column(column)
    with op.batch_alter_table("saved_filters") as batch:
        batch.drop_column("created_at")
        batch.drop_column("updated_at")


def _drop_repeated() -> None:
    """Drop each unmanaged collection whose server collection another one holds.

    The app keeps one holder, so nothing would ever remove the other.
    """
    op.execute("""
        DELETE FROM media_collections
        WHERE id NOT IN (SELECT collection_id FROM collection_rules)
        AND EXISTS (
            SELECT 1 FROM collection_libraries AS part
            JOIN collection_libraries AS other
            ON other.server_id = part.server_id
            AND other.server_item_id = part.server_item_id
            WHERE part.collection_id = media_collections.id
            AND other.collection_id != media_collections.id
            AND (
                other.collection_id < media_collections.id
                OR other.collection_id IN (SELECT collection_id FROM collection_rules)
            )
        )
    """)
    for statement in (
        """DELETE FROM assets
        WHERE collection_id NOT IN (SELECT id FROM media_collections)""",
        "DELETE FROM asset_deliveries WHERE asset_id NOT IN (SELECT id FROM assets)",
        """DELETE FROM media_collection_members
        WHERE collection_id NOT IN (SELECT id FROM media_collections)""",
        """DELETE FROM collection_libraries
        WHERE collection_id NOT IN (SELECT id FROM media_collections)""",
    ):
        op.execute(statement)


def _create_tables() -> None:
    op.create_table(
        "collection_copies",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("collection_id", sa.Integer(), nullable=False),
        sa.Column("server_id", sa.Integer(), nullable=False),
        sa.Column("server_item_id", sa.String(), nullable=True),
        sa.Column("server_path", sa.String(), nullable=True),
        sa.Column("smart", sa.Boolean(), nullable=False),
        sa.Column("applied", sa.JSON(), nullable=True),
        sa.Column("problem", sa.String(), nullable=True),
        sa.Column("members_sent_at", sa.DateTime(), nullable=True),
        sa.CheckConstraint(
            "json_valid(applied) AND json_type(applied) != 'null'",
            name="ck_collection_copies_applied_json",
        ),
        sa.ForeignKeyConstraint(
            ["collection_id"], ["media_collections.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["server_id"], ["media_servers.id"], ondelete="RESTRICT"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "server_id", "server_item_id", name="uq_collection_copies_server"
        ),
        sa.UniqueConstraint(
            "id", "collection_id", name="uq_collection_copies_collection"
        ),
    )
    op.create_index(
        "ix_collection_copies_collection_id", "collection_copies", ["collection_id"]
    )
    op.create_table(
        "collection_libraries",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("copy_id", sa.Integer(), nullable=False),
        sa.Column("collection_id", sa.Integer(), nullable=False),
        sa.Column("library_id", sa.String(), nullable=False),
        sa.Column("media_type", sa.String(length=5), nullable=False),
        sa.Column("criteria", sa.JSON(), nullable=True),
        sa.CheckConstraint(_MEDIA_TYPES, name="ck_collection_libraries_media_type"),
        sa.CheckConstraint(
            "json_valid(criteria) AND json_type(criteria) != 'null'",
            name="ck_collection_libraries_criteria_json",
        ),
        sa.ForeignKeyConstraint(
            ["copy_id", "collection_id"],
            ["collection_copies.id", "collection_copies.collection_id"],
            name="fk_collection_libraries_copy",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["library_id", "media_type"],
            ["libraries.id", "libraries.media_type"],
            name="fk_collection_libraries_library",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "collection_id", "library_id", name="uq_collection_library"
        ),
    )
    op.create_index("ix_collection_libraries_copy", "collection_libraries", ["copy_id"])
    op.create_index(
        "ix_collection_libraries_media_type", "collection_libraries", ["media_type"]
    )


def _store_copies(parts: list[dict[str, Any]]) -> None:
    """Store each collection's parts as the copies they are part of."""
    conn = op.get_bind()
    copies: dict[tuple[object, ...], list[dict[str, Any]]] = {}
    owners: dict[tuple[int, str], int] = {}
    for part in parts:
        collection_id, server_id = part["collection_id"], part["server_id"]
        if held := part["server_item_id"]:
            owner = owners.setdefault((server_id, held), collection_id)
            if owner != collection_id:
                # Another managed collection holds it, so this one's is made anew.
                part["server_item_id"] = part["server_path"] = held = None
        # A server an upgrade found may not say its kind until Overture starts,
        # so a sync joins the copies of one that keeps a single collection.
        copy = held or f"library {part['library_id']}"
        copies.setdefault((collection_id, server_id, copy), []).append(part)
    for libraries in copies.values():
        lead = libraries[0]
        libraries.sort(key=lambda part: part["id"])
        copy_id = conn.execute(
            sa.text(
                "INSERT INTO collection_copies (collection_id, server_id, "
                "server_item_id, server_path, smart, applied) VALUES (:collection_id, "
                ":server_id, :server_item_id, :server_path, :smart, :applied) "
                "RETURNING id"
            ),
            {
                **{
                    name: lead[name]
                    for name in (
                        "collection_id",
                        "server_id",
                        "server_item_id",
                        "server_path",
                    )
                },
                "smart": lead["server_item_id"] is not None and _smart(lead),
                "applied": _applied(lead, libraries),
            },
        ).scalar_one()
        for part in libraries:
            conn.execute(
                sa.text(
                    "INSERT INTO collection_libraries (id, copy_id, collection_id, "
                    "library_id, media_type, criteria) VALUES (:id, :copy_id, "
                    ":collection_id, :library_id, :media_type, :criteria)"
                ),
                {
                    "copy_id": copy_id,
                    **{
                        name: part[name]
                        for name in (
                            "id",
                            "collection_id",
                            "library_id",
                            "media_type",
                            "criteria",
                        )
                    },
                },
            )


def _smart(part: dict[str, Any]) -> bool:
    """Whether the server evaluates its collection's members, as only Plex does."""
    return bool(part["kind"] == "smart" and part["server_type"] not in _NEVER_SMART)


def _applied(lead: dict[str, Any], libraries: list[dict[str, Any]]) -> str | None:
    """The choices the last sync is known to have sent, as the app names them."""
    if lead["rule_id"] is None or lead["unsynced"]:
        return None
    if lead["last_error"] is not None:
        # Some of it may have reached the server.
        return "{}"
    selects = {
        "libraries": {
            part["library_id"]: json.loads(part["criteria"])
            if part["criteria"] is not None
            else None
            for part in libraries
        },
        "limit": lead["item_limit"],
        "smart": _smart(lead),
    }
    return json.dumps(
        {
            "title": lead["title"],
            "summary": lead["summary"] or "",
            "sort_title": lead["sort_title"] or "",
            "order": lead["order_type"],
            "mode": lead["collection_mode"],
            "filtering": lead["collection_filtering"],
            "visibility": [
                bool(lead["visible_home"]),
                bool(lead["visible_shared"]),
                bool(lead["visible_library"]),
            ],
            "criteria": sha256(
                json.dumps(selects, sort_keys=True).encode()
            ).hexdigest(),
        }
    )
