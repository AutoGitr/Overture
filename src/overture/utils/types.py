"""JSON values, and any value made into one."""

lazy from collections.abc import Mapping, Sequence
lazy from functools import cache
lazy from typing import Any, cast

lazy from pydantic import TypeAdapter

type JsonValue = (
    str | int | float | bool | Sequence[JsonValue] | Mapping[str, JsonValue] | None
)


@cache
def _anything() -> TypeAdapter[Any]:
    return TypeAdapter(Any)


def as_json(value: object) -> JsonValue:
    """*value* as plain JSON: models by their own serialisers, dates as text."""
    return cast("JsonValue", _anything().dump_python(value, mode="json"))
