"""The key the database gave a stored row."""

lazy from typing import Protocol

lazy from overture.utils.present import present


class _Row(Protocol):
    @property
    def id(self) -> int | None: ...


def stored_id(row: _Row) -> int:
    """Return the primary key the database gave *row*.

    Raises:
        ValueError: When *row* is not stored yet.
    """
    return present(row.id, f"The {type(row).__name__}'s ID")
