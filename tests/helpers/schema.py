"""The schema the migration scripts end at."""

lazy from alembic.script import ScriptDirectory

lazy from overture.db.session import alembic_config


def head_revision() -> str:
    """Return the newest migration's revision ID."""
    (revision,) = ScriptDirectory.from_config(alembic_config()).get_heads()
    return revision
