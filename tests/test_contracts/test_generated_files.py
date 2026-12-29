"""The files generated from the backend's own definitions."""

lazy from collections.abc import Callable
lazy from pathlib import Path

lazy import pytest

lazy from scripts.contracts import OUTPUTS, render_openapi_schema


@pytest.mark.parametrize(
    ("path", "render"),
    [
        pytest.param(path, render, id=path.name)
        for path, render in OUTPUTS
        if render is not render_openapi_schema
    ],
)
def test_a_generated_file_holds_what_the_backend_says(
    path: Path, render: Callable[[], str]
) -> None:
    assert render() == path.read_text(encoding="utf-8")
