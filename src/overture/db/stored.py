"""The key the database gave a stored row."""

lazy from typing import Protocol


class _Row(Protocol):
    @property
    def id(self) -> int | None: ...


def stored_id(row: _Row) -> int:
    """Return the primary key the database gave *row*.

    Raises:
        ValueError: When *row* is not stored yet.
    """
    if row.id is None:
        raise ValueError(f"The {type(row).__name__} is not stored yet")
    return row.id
