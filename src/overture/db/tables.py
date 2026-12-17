"""Every table Overture keeps, found from the models rather than listed by hand."""

lazy import importlib
lazy import inspect
lazy import pkgutil
lazy from collections.abc import Iterable
lazy from pathlib import Path
lazy from typing import Any

lazy from sqlalchemy.orm import QueryableAttribute
lazy from sqlmodel import SQLModel, Table
lazy from sqlmodel.sql.expression import Select

#: The package the table models live in, named rather than imported: this
#: module is what imports each of them.
MODELS_PACKAGE = f"{__package__}.models"


def table_models() -> list[type[SQLModel]]:
    """Every table model, by table name; its docstring says what its rows are."""
    for module in pkgutil.iter_modules([str(Path(__file__).with_name("models"))]):
        importlib.import_module(f"{MODELS_PACKAGE}.{module.name}")
    found: list[type[SQLModel]] = []
    pending = list(SQLModel.__subclasses__())
    while pending:
        model = pending.pop()
        pending.extend(model.__subclasses__())
        if "__table__" in vars(model) and model.__module__.startswith(MODELS_PACKAGE):
            found.append(model)
    return sorted(found, key=lambda model: table_of(model).name)


def table_of(model: type[SQLModel]) -> Table:
    """The table a table model maps."""
    table: Table = vars(model)["__table__"]
    return table


def table_description(model: type[SQLModel]) -> str:
    """The first line of the model's own docstring, never one it inherits."""
    doc = vars(model).get("__doc__")
    return inspect.cleandoc(doc).split("\n", 1)[0] if isinstance(doc, str) else ""


table_models()

#: Schema for every table the models declare. Depend on this rather than on
#: ``SQLModel.metadata`` directly: reaching it through this module is what
#: guarantees every model has been imported and registered its table.
metadata = SQLModel.metadata


def related(
    relationship: Any,  # ruff: ignore[any-type] -- SQLModel types it as its value
) -> QueryableAttribute[Any]:
    """A relationship as the loader options take it."""
    return relationship


def select_columns(columns: Iterable[Any]) -> Select[*tuple[Any, ...]]:
    """Select columns held in a list, whose number :func:`select` cannot type."""
    return Select(*columns)
