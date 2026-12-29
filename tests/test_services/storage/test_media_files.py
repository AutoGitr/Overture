"""Writing, renaming and hashing the asset files beside media."""

lazy from collections.abc import Generator
lazy from contextlib import contextmanager
lazy from pathlib import Path
lazy from unittest.mock import Mock

lazy import pytest

lazy from overture.services.storage import media_files
lazy from overture.services.storage.media_files import (
    PathTraversalError,
    TargetDirectoryMissingError,
)
lazy from overture.utils.file import StagedFile
lazy from tests.helpers.factories import JPEG, PNG


def test_only_a_regular_file_in_a_folder_can_be_a_target(tmp_path: Path) -> None:
    folder = tmp_path / "Movie"
    folder.mkdir()
    file = folder / "poster.jpg"
    file.write_bytes(JPEG)
    (folder / "poster.png").symlink_to(file)

    with pytest.raises(TargetDirectoryMissingError):
        media_files.validate_target(str(file / "poster.jpg"), str(file))
    with pytest.raises(PathTraversalError, match="not a regular file"):
        media_files.validate_target(str(folder / "poster.png"), str(tmp_path))


def test_a_folder_swapped_for_a_link_while_writing_is_left_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    movie, other = tmp_path / "Movie", tmp_path / "Other"
    movie.mkdir()
    other.mkdir()
    staged = media_files.staged_file

    @contextmanager
    def swapped(directory: Path) -> Generator[StagedFile]:
        with staged(other) as file:
            directory.rmdir()
            directory.symlink_to(other)
            yield file

    monkeypatch.setattr(media_files, "staged_file", swapped)

    with pytest.raises(PathTraversalError, match="changed while"):
        media_files.write_file(str(movie / "poster.jpg"), JPEG, str(tmp_path))

    assert list(other.iterdir()) == []


@pytest.mark.parametrize("change", ["deleted", "replaced", "unreadable"])
def test_a_file_changed_while_it_is_hashed_has_no_hash(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    file = tmp_path / "poster.jpg"
    file.write_bytes(JPEG)

    def changed(path: Path) -> str | None:
        if change == "deleted":
            path.unlink()
        elif change == "replaced":
            path.write_bytes(JPEG * 2)
        return None if change == "unreadable" else "hash"

    monkeypatch.setattr(media_files, "compute_file_hash", changed)

    assert media_files.stored_file(file) is None


def test_a_folder_is_no_stored_file_and_a_sibling_image_is_not_identical(
    tmp_path: Path,
) -> None:
    assert media_files.stored_file(tmp_path) is None
    poster = tmp_path / "poster.jpg"
    stored = media_files.write_file(str(poster), JPEG, str(tmp_path))
    (tmp_path / "poster.png").write_bytes(PNG)
    assert media_files.identical_file(str(poster), stored.file_hash) is None


@pytest.mark.parametrize("current", ["Poster.jpg", "cover.jpg"])
def test_a_rename_never_replaces_another_file(tmp_path: Path, current: str) -> None:
    source, poster = tmp_path / current, tmp_path / "poster.jpg"
    source.write_bytes(JPEG)
    if poster.exists():
        pytest.skip("This filesystem ignores case, so both names are one file")
    poster.write_bytes(PNG)

    with pytest.raises(FileExistsError):
        media_files.rename_file(source, poster, str(tmp_path))
    assert (source.read_bytes(), poster.read_bytes()) == (JPEG, PNG)


def test_a_second_name_of_one_file_is_another_file(tmp_path: Path) -> None:
    cover, poster = tmp_path / "cover.jpg", tmp_path / "poster.jpg"
    cover.write_bytes(JPEG)
    poster.hardlink_to(cover)

    with pytest.raises(FileExistsError):
        media_files.rename_file(cover, poster, str(tmp_path))


def test_a_rename_stands_when_its_permissions_cannot_be_set(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    cover, poster = tmp_path / "cover.jpg", tmp_path / "poster.jpg"
    cover.write_bytes(JPEG)
    monkeypatch.setattr(
        Path, "chmod", Mock(side_effect=PermissionError("not the owner"))
    )

    media_files.rename_file(cover, poster, str(tmp_path))

    assert poster.read_bytes() == JPEG
    assert "Could not set permissions" in caplog.text
