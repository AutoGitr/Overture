"""A value another rule guarantees is read as present, or named when it is not."""

lazy import pytest

lazy from overture.utils.present import present


def test_a_value_is_returned_as_it_is() -> None:
    assert present(0, "The count") == 0


def test_a_missing_value_is_named() -> None:
    with pytest.raises(ValueError, match="The show's TMDB ID is missing"):
        present(None, "The show's TMDB ID")
