"""Disk-backed temporary directories attributable to Overture operations."""

lazy import shutil
lazy import tempfile
lazy from pathlib import Path

_OPERATIONS_DIR = ".tmp"
_OPERATION_PREFIX = "overture-operation-"


def operation_directory(config_dir: Path) -> tempfile.TemporaryDirectory[str]:
    """A directory for bulk temporary files, on the persistent config filesystem."""
    root = config_dir / _OPERATIONS_DIR
    root.mkdir(parents=True, exist_ok=True)
    return tempfile.TemporaryDirectory(prefix=_OPERATION_PREFIX, dir=root)


def clean_abandoned_operations(config_dir: Path) -> None:
    """Remove only owned operation directories before runtime producers start."""
    root = (config_dir / _OPERATIONS_DIR).resolve()
    for candidate in root.glob(f"{_OPERATION_PREFIX}*"):
        if candidate.is_symlink() or not candidate.is_dir():
            continue
        shutil.rmtree(candidate, ignore_errors=True)
