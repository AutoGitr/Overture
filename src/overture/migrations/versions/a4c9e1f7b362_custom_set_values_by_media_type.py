"""Give each custom set value its criteria per media type.

A custom set's value held one criteria group that every library of the set
tested, so a set of movies and shows could not name a movie collection by its
TMDB collection and a show by its own. A value now holds criteria per media
type, and makes collections only of the media types it names. Each value takes
its group for each media type of the set's libraries, so it selects what it
did; a set whose libraries are all gone takes it for every media type. The
sets OvertureDB's presets were saved from, as Overture kept them, take it for
each media type the preset's set holds.

Revision ID: a4c9e1f7b362
Revises: f9c2a7d4b318
Create Date: 2026-12-04 10:00:00.000000

"""

import json
from collections.abc import Callable, Sequence
from typing import Any

import sqlalchemy as sa
from alembic import op

revision: str = "a4c9e1f7b362"
down_revision: str | Sequence[str] | None = "f9c2a7d4b318"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

#: Every media type, as the app named them when this was written.
_MEDIA_TYPES = ("movie", "show")

#: Rewrites a set's custom values, given the media types the set holds.
type Convert = Callable[[list[dict[str, Any]], Sequence[str]], list[dict[str, Any]]]


def _by_media_type(
    values: list[dict[str, Any]], media_types: Sequence[str]
) -> list[dict[str, Any]]:
    return [
        {
            **value,
            "criteria": dict.fromkeys(media_types, value["criteria"]),
        }
        for value in values
    ]


def _shared(
    values: list[dict[str, Any]], media_types: Sequence[str]
) -> list[dict[str, Any]]:
    """One group per value: a value's movie criteria, else its show criteria.

    The version before tested one group in every library, so a value that held
    different criteria per media type keeps those of the first it names.
    """
    del media_types
    return [
        {
            **value,
            "criteria": next(
                value["criteria"][media_type]
                for media_type in _MEDIA_TYPES
                if media_type in value["criteria"]
            ),
        }
        for value in values
    ]


def _convert(convert: Convert) -> None:
    connection = op.get_bind()
    held: dict[str, set[str]] = {}
    for library_id, media_type in connection.execute(
        sa.text("SELECT id, media_type FROM libraries")
    ):
        held.setdefault(library_id, set()).add(media_type)
    # A JSON column holds null as JSON's null, which no SQL NULL test excludes.
    for group_id, text in connection.execute(
        sa.text(
            "SELECT id, generator FROM collection_groups "
            "WHERE json_type(generator) = 'object'"
        )
    ).all():
        generator = json.loads(text)
        if not generator.get("custom_values"):
            continue
        found = set[str]().union(
            *(held.get(library_id, set()) for library_id in generator["library_ids"])
        )
        media_types = [m for m in _MEDIA_TYPES if m in found] or list(_MEDIA_TYPES)
        generator["custom_values"] = convert(generator["custom_values"], media_types)
        connection.execute(
            sa.text("UPDATE collection_groups SET generator = :g WHERE id = :id"),
            {"g": json.dumps(generator), "id": group_id},
        )
    for use_id, text in connection.execute(
        sa.text(
            "SELECT id, definition FROM preset_uses "
            "WHERE json_type(definition, '$.generator.custom_values') = 'array'"
        )
    ).all():
        definition = json.loads(text)
        generator = definition["generator"]
        generator["custom_values"] = convert(
            generator["custom_values"], generator["media_types"]
        )
        connection.execute(
            sa.text("UPDATE preset_uses SET definition = :d WHERE id = :id"),
            {"d": json.dumps(definition), "id": use_id},
        )


def upgrade() -> None:
    _convert(_by_media_type)


def downgrade() -> None:
    _convert(_shared)
