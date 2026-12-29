"""Tests for temporary operations directories."""

lazy from pathlib import Path

lazy from overture.utils.temporary import (
    clean_abandoned_operations,
    operation_directory,
)


def test_an_operation_directory_goes_with_what_it_holds(tmp_path: Path) -> None:
    with operation_directory(tmp_path) as name:
        folder = Path(name)
        assert folder.is_relative_to(tmp_path)
        (folder / "file.txt").write_text("content")

    assert not folder.exists()


def test_clean_abandoned_operations_removes_only_owned_temp_dirs(
    tmp_path: Path,
) -> None:
    # 1. Real database/config files in config_dir must NEVER be touched
    db_file = tmp_path / "overture.db"
    db_file.write_text("sqlite database")
    backup_dir = tmp_path / "backups"
    backup_dir.mkdir()
    (backup_dir / "backup.db").write_text("backup")

    # 2. Setup .tmp with abandoned operation and unrelated files
    tmp_root = tmp_path / ".tmp"
    tmp_root.mkdir()

    abandoned = tmp_root / "overture-operation-12345"
    abandoned.mkdir()
    (abandoned / "temp.bin").write_bytes(b"data")

    # Unrelated files or folders inside .tmp must NEVER be deleted
    unrelated_file = tmp_root / "custom.txt"
    unrelated_file.write_text("keep me")
    unrelated_dir = tmp_root / "other-dir"
    unrelated_dir.mkdir()
    link = tmp_root / "overture-operation-link"
    link.symlink_to(backup_dir)

    clean_abandoned_operations(tmp_path)

    # Abandoned op is cleaned up
    assert not abandoned.exists()

    # Unrelated items and config files are completely untouched
    assert unrelated_file.exists()
    assert unrelated_dir.exists()
    assert db_file.exists()
    assert (backup_dir / "backup.db").exists()
    assert link.is_symlink()
