"""Build the database the current version writes, to test upgrading it later.

``scripts/release.sh`` runs it for each release before tagging it. It writes two
databases through Overture's own models, each with one row in every table: in
the ``empty`` one every field a row may leave empty is left so, and in the
``full`` one each is filled where the constraints admit it. Required fields take
the first value a constraint admits, and the rest their defaults. So the rows
hold what the release stores, such as JSON's ``null`` for a JSON field it left
empty, rather than what a test author pictured. Both are kept as SQL under
``tests/fixtures/databases/``, which ``tests/test_db/test_release_upgrades.py``
upgrades to the current schema.
"""

lazy import sqlite3
lazy import tempfile
lazy from contextlib import closing
lazy from datetime import UTC, date, datetime
lazy from pathlib import Path
lazy from types import UnionType
lazy from typing import Any, get_args, get_origin, is_typeddict

lazy from sqlalchemy.exc import IntegrityError
lazy from sqlmodel import Session, create_engine

lazy from overture.db import metadata
lazy from overture.db.columns import table_of
lazy from overture.db.session import run_migrations
lazy from overture.db.tables import table_models
lazy from overture.version import APP_VERSION

FIXTURES = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "databases"


def _plain(annotation: Any) -> Any:
    """The type an optional field holds when it holds a value."""
    if get_origin(annotation) is UnionType:
        return next(arg for arg in get_args(annotation) if arg is not type(None))
    return annotation


def _value(column: Any, annotation: Any, ordinal: int) -> object:
    """A value of the column's type, told apart from other rows' by *ordinal*."""
    enums: list[str] | None = getattr(column.type, "enums", None)
    if enums:
        return enums[0]
    # JSON columns take any value, so the field says which it holds.
    python_type: Any = column.type.python_type
    if python_type is object:
        plain = _plain(annotation)
        python_type = get_origin(plain) or plain
    # A NewType, such as a URL type, is stored as the type it wraps.
    while (wrapped := getattr(python_type, "__supertype__", None)) is not None:
        python_type = wrapped
    if is_typeddict(python_type):
        python_type = dict
    values: dict[type, object] = {
        str: f"value {ordinal}",
        int: ordinal,
        float: float(ordinal),
        bool: ordinal % 2 == 0,
        datetime: datetime(2026, 1, ordinal, tzinfo=UTC),
        date: date(2026, 1, ordinal),
        dict: {},
        list: [],
    }
    return values[python_type]


class _Table:
    """One table, and the rows its model writes to it."""

    def __init__(self, model: Any) -> None:
        self.table = table_of(model)
        self.fields = model.model_fields

    def _needs_value(self, column: Any) -> bool:
        return bool(
            not column.nullable
            and column.default is None
            and column.server_default is None
            and column is not self.table.autoincrement_column
            and self.fields[column.name].is_required()
        )

    def required(self, ordinal: int) -> dict[str, object]:
        """The fields a row must be given, told apart from others by *ordinal*."""
        return {
            column.name: _value(column, self.fields[column.name].annotation, ordinal)
            for column in self.table.columns
            if not column.foreign_keys and self._needs_value(column)
        }

    def references(
        self, inserted: dict[str, dict[str, object]]
    ) -> tuple[dict[str, object], dict[str, object]]:
        """The rows of other tables a row refers to: those it must, and may."""
        required: dict[str, object] = {}
        optional: dict[str, object] = {}
        for column in self.table.columns:
            if foreign := next(iter(column.foreign_keys), None):
                parent = inserted.get(foreign.column.table.name, {})
                target = optional if column.nullable else required
                target[column.name] = parent.get(foreign.column.name)
        return required, optional

    def optional(self) -> dict[str, object]:
        """A value for each field a row may leave empty, other than a reference."""
        return {
            column.name: _value(column, self.fields[column.name].annotation, 2)
            for column in self.table.columns
            if column.nullable and not column.foreign_keys
        }


#: The databases written, by what their rows' optional fields hold.
VARIANTS = ("empty", "full")


def write(stem: Path) -> None:
    """Write each database, as ``<stem>.<variant>.sql``."""
    for variant in VARIANTS:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "release.db"
            _fill(path, filled=variant == "full")
            with closing(sqlite3.connect(path)) as database:
                stem.with_name(f"{stem.name}.{variant}.sql").write_text(
                    "\n".join(database.iterdump()) + "\n", encoding="utf-8"
                )


def _fill(path: Path, *, filled: bool) -> None:
    """Write one row to every table at *path* through the models.

    With *filled*, each field a row may leave empty holds a value where the
    constraints admit one.
    """
    models = {table_of(model).name: model for model in table_models()}
    engine = create_engine(f"sqlite:///{path}")
    with engine.begin() as connection:
        run_migrations(connection)
    inserted: dict[str, dict[str, object]] = {}
    with Session(engine) as session:

        def admitted(model: Any, fields: dict[str, object], *, keep: bool) -> Any:
            """Insert a row of *fields*, kept or rolled back; ``None`` if refused."""
            try:
                with session.begin_nested() as savepoint:
                    row = model(**fields)
                    session.add(row)
                    session.flush()
                    if not keep:
                        savepoint.rollback()
            except IntegrityError:
                return None
            return row

        for table in metadata.sorted_tables:
            model = models[table.name]
            rows = _Table(model)
            references, may_reference = rows.references(inserted)
            # A row may need none of its optional references, or exactly one,
            # such as artwork owned by a title, a season or a collection.
            base = next(
                (
                    fields
                    for chosen in (
                        {},
                        *({name: ref} for name, ref in may_reference.items()),
                    )
                    if admitted(
                        model,
                        fields := {**rows.required(1), **references, **chosen},
                        keep=False,
                    )
                    is not None
                ),
                None,
            )
            if base is None:
                raise RuntimeError(f"No row of {table.name} is admitted")
            # The models' own rules refuse some values, such as a date in
            # another format, or a link beside an upload; a full row takes
            # each value in turn that its row still admits.
            fields = dict(base)
            for name, value in (rows.optional() if filled else {}).items():
                if admitted(model, {**fields, name: value}, keep=False) is not None:
                    fields[name] = value
            row = admitted(model, fields, keep=True)
            if row is None:
                raise RuntimeError(f"The {table.name} row is not admitted")
            inserted[table.name] = {
                column.name: getattr(row, column.name) for column in table.columns
            }
        session.commit()
    engine.dispose()


if __name__ == "__main__":
    FIXTURES.mkdir(parents=True, exist_ok=True)
    write(FIXTURES / f"v{APP_VERSION}")
