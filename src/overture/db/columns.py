"""Enum columns shared by the persistence models.

These keep the mapping from a :mod:`overture.domain` enum to its stored form in
one place: values (not member names) are persisted, rows load back as enum
members, and the set of values a column accepts is enforced by the database
rather than only by the code that writes it.
"""

lazy import types
lazy from collections.abc import Sequence
lazy from enum import StrEnum
lazy from typing import Any, get_args, get_origin

# SQLModel re-exports no ``event``; the listeners coerce enum values.
lazy from sqlalchemy import event
lazy from sqlalchemy.orm.attributes import set_committed_value
lazy from sqlmodel import JSON, CheckConstraint, SQLModel, Table, inspect
lazy from sqlmodel import Enum as SAEnum


def _enum_values(enum_type: type[StrEnum]) -> list[str]:
    """Return the values SQLAlchemy should persist for *enum_type*."""
    return [member.value for member in enum_type]


def enum_type(
    enum_cls: type[StrEnum],
) -> Any:  # ruff: ignore[any-type] -- SQLModel types ``sa_type`` as a class, and takes an instance
    """Return an SAEnum type storing *enum_cls* members by value.

    The database constraint comes from :func:`typed_columns`, which names it.
    """
    return SAEnum(
        enum_cls,
        native_enum=False,
        create_constraint=False,
        values_callable=_enum_values,
    )


def _enum_annotation(annotation: object) -> type[StrEnum] | None:
    """Return the :class:`StrEnum` an annotation resolves to, if any."""
    if isinstance(annotation, type) and issubclass(annotation, StrEnum):
        return annotation
    if get_origin(annotation) is types.UnionType:
        for arg in get_args(annotation):
            if isinstance(arg, type) and issubclass(arg, StrEnum):
                return arg
    return None


def _enum_list_annotation(annotation: object) -> type[StrEnum] | None:
    """Return the :class:`StrEnum` a ``list[...]`` annotation holds, if any."""
    for candidate in (annotation, *get_args(annotation)):
        if get_origin(candidate) is list:
            return _enum_annotation(get_args(candidate)[0])
    return None


def table_of(model: type[SQLModel]) -> Table:
    """The table a table model maps."""
    table: Table = vars(model)["__table__"]
    return table


def json_check(column: str) -> str:
    """The SQL a JSON column's values satisfy: valid JSON, and never JSON's null."""
    return f"json_valid({column}) AND json_type({column}) != 'null'"


def typed_columns(model: type[SQLModel]) -> None:
    """Make a table model's enum and JSON columns hold only what their type does.

    Every enum column gets a CHECK constraint, ``ck_<table>_<column>``,
    admitting its values, and every JSON column one, ``ck_<table>_<column>_json``,
    admitting valid JSON other than ``null``, so neither depends on the code
    that writes it; an empty JSON column holds SQL ``NULL``. Table
    models skip Pydantic validation, so a plain string handed to the constructor
    would sit in the attribute until the database round-tripped it - close
    enough to work, different enough to surprise; constructor arguments are
    coerced to the enum instead. A JSON list of enum values loads as strings,
    so it is coerced both when constructed and when loaded.
    """
    table = table_of(model)
    enum_fields = {
        name: enum_cls
        for name, field in model.model_fields.items()
        if (enum_cls := _enum_annotation(field.annotation)) is not None
    }
    enum_lists = {
        name: enum_cls
        for name, field in model.model_fields.items()
        if (enum_cls := _enum_list_annotation(field.annotation)) is not None
    }
    for name, enum_cls in enum_fields.items():
        values = ", ".join(f"'{member.value}'" for member in enum_cls)
        table.append_constraint(
            CheckConstraint(f"{name} IN ({values})", name=f"ck_{table.name}_{name}")
        )
    for column in inspect(model).columns:
        if isinstance(column.type, JSON):
            # SQLAlchemy writes None as JSON's null by default, which no SQL
            # NULL test sees; one form of "no value" keeps queries and
            # migrations honest.
            column.type = JSON(none_as_null=True)
            table.append_constraint(
                CheckConstraint(
                    json_check(column.name),
                    name=f"ck_{table.name}_{column.name}_json",
                )
            )

    _coerce_enums(model, enum_fields, enum_lists)


def _coerce_enums(
    model: type[SQLModel],
    enum_fields: dict[str, type[StrEnum]],
    enum_lists: dict[str, type[StrEnum]],
) -> None:
    """Make *model*'s enum attributes, and its JSON lists of them, hold members."""

    def _coerce(
        _target: object, _args: Sequence[object], kwargs: dict[str, Any]
    ) -> None:
        for name, enum_cls in enum_fields.items():
            value = kwargs.get(name)
            if value is not None and not isinstance(value, enum_cls):
                kwargs[name] = enum_cls(value)
        for name, enum_cls in enum_lists.items():
            if (values := kwargs.get(name)) is not None:
                kwargs[name] = [enum_cls(value) for value in values]

    def _coerce_loaded(target: object, *_: object) -> None:
        for name, enum_cls in enum_lists.items():
            if (values := getattr(target, name, None)) is not None:
                set_committed_value(target, name, [enum_cls(value) for value in values])

    event.listen(model, "init", _coerce)
    if enum_lists:
        event.listen(model, "load", _coerce_loaded)
        event.listen(model, "refresh", _coerce_loaded)
