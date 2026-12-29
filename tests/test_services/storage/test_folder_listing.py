"""What one pass over a title's folders remembers of the disk."""

lazy from pathlib import Path

lazy from overture.services.storage.assets import FolderListing


def test_folders_are_compared_as_they_were_first_seen(tmp_path: Path) -> None:
    folder, other = tmp_path / "Movie", tmp_path / "Other"
    folder.mkdir()
    other.mkdir()
    link = tmp_path / "link"
    link.symlink_to(folder)
    listing = FolderListing()

    assert listing.same_folder(folder, link)
    assert not listing.same_folder(folder, other)
    assert not listing.same_folder(folder, tmp_path / "missing")
    link.unlink()
    assert listing.same_folder(folder, link)
