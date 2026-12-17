"""JSON values, and any value made into one."""

lazy from collections.abc import Mapping, Sequence
lazy from functools import cache
lazy from typing import Any

lazy from pydantic import TypeAdapter

type JsonValue = (
    str | int | float | bool | Sequence[JsonValue] | Mapping[str, JsonValue] | None
)


@cache
def _anything() -> TypeAdapter[Any]:
    return TypeAdapter(Any)


def as_json_object(values: Mapping[str, object]) -> dict[str, JsonValue]:
    """*values* as plain JSON: models by their own serialisers, dates as text."""
    plain: dict[str, JsonValue] = _anything().dump_python(dict(values), mode="json")
    return plain
