"""What Overture reads of the theme in a collection's folder."""

lazy from pathlib import Path

lazy import pytest

lazy from overture.services.storage import collection_folders
lazy from overture.services.storage.collection_folders import inspect_theme_file
lazy from overture.utils.assets import THEME_FILENAME
lazy from overture.utils.errors import ConflictError


def test_a_theme_is_a_file_that_stays_the_same_while_it_is_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    theme = tmp_path / THEME_FILENAME
    assert inspect_theme_file(tmp_path) is None
    theme.mkdir()
    with pytest.raises(ConflictError, match="not a regular file"):
        inspect_theme_file(tmp_path)
    theme.rmdir()
    theme.write_bytes(b"theme")
    facts = inspect_theme_file(tmp_path)
    assert facts is not None
    assert facts.file_size == 5
    assert inspect_theme_file(tmp_path, facts) is facts

    def vanished(_path: Path) -> None:
        return None

    monkeypatch.setattr(collection_folders, "compute_file_hash", vanished)
    with pytest.raises(ConflictError, match="changed while it was inspected"):
        inspect_theme_file(tmp_path)
