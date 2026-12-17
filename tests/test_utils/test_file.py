"""Writing files so that they last, and naming who writes them."""

lazy import errno
lazy from pathlib import Path
lazy from types import SimpleNamespace

lazy import pytest

lazy from overture.utils import file


def test_windows_names_its_user_and_syncs_no_directory(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    assert file.process_owner().startswith("UID=")
    # Without ``open`` and ``fsync``, so reaching for either fails the test.
    monkeypatch.setattr(file, "os", SimpleNamespace(name="nt"))

    assert file.process_owner() == "the current Windows user"
    file.sync_directory(tmp_path)


def test_only_a_filesystem_without_directory_sync_is_forgiven(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    failure = OSError(errno.EINVAL, "not supported")

    def fsync(_descriptor: int) -> None:
        raise failure

    monkeypatch.setattr(file.os, "fsync", fsync)
    file.sync_directory(tmp_path)

    failure = OSError(errno.EIO, "disk error")
    with pytest.raises(OSError, match="disk error"):
        file.sync_directory(tmp_path)
