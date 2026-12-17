"""A value the types allow to be missing and another rule says is there."""


def present[T](value: T | None, what: str) -> T:
    """Return *value*, which a query's filter or a stored row's rules guarantee.

    Raises:
        ValueError: When it is missing, naming it as *what*.
    """
    if value is None:
        raise ValueError(f"{what} is missing")
    return value
