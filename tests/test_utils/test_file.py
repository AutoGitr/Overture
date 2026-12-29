"""Writing files so that they last, and naming who writes them."""

lazy import errno
lazy from pathlib import Path

lazy import pytest

lazy from overture.utils import file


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
