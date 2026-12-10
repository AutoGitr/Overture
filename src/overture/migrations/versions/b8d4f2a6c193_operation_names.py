"""Name each job after the operation that runs it, as the interface does.

Assets runs, the Renamer and the audit kept older names: ``bulk_art``,
``bulk_theme``, ``asset_scan``, ``server_audit`` and ``server_audit_fix``, and
events named ``match``, ``theme``, ``assets.scan`` and ``server.audit``. Each
run, its stored summary and each notification rule take the new names.

Revision ID: b8d4f2a6c193
Revises: c3f8a5d1e926
Create Date: 2026-12-10 20:00:00.000000

"""

import json
from collections.abc import Mapping, Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "b8d4f2a6c193"
down_revision: str | Sequence[str] | None = "c3f8a5d1e926"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

#: Each kind as it was named and as it is, in the order the model lists them.
_OLD = (
    "sync",
    "bulk_art",
    "bulk_theme",
    "asset_scan",
    "server_audit",
    "server_audit_fix",
    "catalog_sync",
    "backup",
    "download",
)
_NEW = (
    "sync",
    "assets_art",
    "assets_themes",
    "renamer",
    "audit",
    "audit_fix",
    "catalog_sync",
    "backup",
    "download",
)
_RENAMED = {old: new for old, new in zip(_OLD, _NEW, strict=True) if old != new}
#: The prefix of each renamed kind's events, under either name.
_PREFIXES = {
    "bulk_art": "match",
    "bulk_theme": "theme",
    "asset_scan": "assets.scan",
    "server_audit": "server.audit",
    "server_audit_fix": "server.audit.fix",
    "assets_art": "assets.art",
    "assets_themes": "assets.themes",
    "renamer": "renamer",
    "audit": "audit",
    "audit_fix": "audit.fix",
}
_TABLES = ("job_runs", "notification_rules")


def _known(values: tuple[str, ...]) -> str:
    return f"kind IN ({', '.join(f"'{value}'" for value in values)})"


def _retype(before: tuple[str, ...], after: tuple[str, ...]) -> None:
    """Let each kind column admit *after*'s values instead of *before*'s."""
    for table in _TABLES:
        with op.batch_alter_table(table) as batch:
            batch.drop_constraint(f"ck_{table}_kind", type_="check")
            batch.alter_column(
                "kind",
                type_=sa.Enum(*after, name="jobkind", native_enum=False),
                existing_type=sa.Enum(*before, name="jobkind", native_enum=False),
                existing_nullable=False,
            )
            batch.create_check_constraint(f"ck_{table}_kind", _known(after))


def _rename(kinds: Mapping[str, str]) -> None:
    """Rename each rule's kind, and each run's kind, event and summary's kind."""
    connection = op.get_bind()
    for old, new in kinds.items():
        connection.execute(
            sa.text("UPDATE notification_rules SET kind = :new WHERE kind = :old"),
            {"new": new, "old": old},
        )
    runs = connection.execute(
        sa.text(
            "SELECT id, kind, event, summary FROM job_runs WHERE kind IN :kinds"
        ).bindparams(sa.bindparam("kinds", expanding=True)),
        {"kinds": list(kinds)},
    ).all()
    for run_id, old, event, summary in runs:
        new = kinds[old]
        status = event.removeprefix(f"{_PREFIXES[old]}.")
        stored = json.loads(summary)
        if isinstance(stored.get("job"), dict):
            stored["job"]["kind"] = new
        connection.execute(
            sa.text(
                "UPDATE job_runs SET kind = :kind, event = :event, summary = :summary "
                "WHERE id = :id"
            ),
            {
                "kind": new,
                "event": f"{_PREFIXES[new]}.{status}",
                "summary": json.dumps(stored),
                "id": run_id,
            },
        )


def upgrade() -> None:
    """Admit both names while each row is renamed, then only the new ones."""
    both = _OLD + tuple(_RENAMED.values())
    _retype(_OLD, both)
    _rename(_RENAMED)
    _retype(both, _NEW)


def downgrade() -> None:
    """Give each row its older name again."""
    both = _NEW + tuple(_RENAMED)
    _retype(_NEW, both)
    _rename({new: old for old, new in _RENAMED.items()})
    _retype(both, _OLD)
