"""The changelog stays well formed and ordered, and a release takes its entries."""

lazy from datetime import date
lazy from pathlib import Path

lazy import pytest

lazy from scripts.changelog import (
    CHANGELOG,
    check,
    release,
    release_notes,
    require_api_entry,
)

TODAY = date(2026, 10, 21)
RELEASED = "## 1.0.0 - 2026-09-01\n\n### 🐛 Bug fixes\n\n- **Zoo:** z.\n- **Art:** a.\n"


def _write(root: Path, unreleased: str) -> Path:
    path = root / CHANGELOG
    path.parent.mkdir(exist_ok=True)
    path.write_text(f"# Changelog\n\n## Unreleased\n\n{unreleased}{RELEASED}")
    return path


def test_a_release_takes_the_unreleased_entries(tmp_path: Path) -> None:
    entries = "### 🐛 Bug fixes\n\n- **Themes:** saved themes play again.\n\n"
    changelog = _write(tmp_path, entries)

    release("1.2.3", tmp_path, today=TODAY)

    assert changelog.read_text() == (
        f"# Changelog\n\n## Unreleased\n\n## 1.2.3 - 2026-10-21\n\n{entries}{RELEASED}"
    )
    assert release_notes("1.2.3", tmp_path) == entries.strip()
    with pytest.raises(ValueError, match="no unreleased entries"):
        release("1.2.4", tmp_path, today=TODAY)
    with pytest.raises(ValueError, match=r"already has a 1\.0\.0 section"):
        release("1.0.0", tmp_path, today=TODAY)
    with pytest.raises(ValueError, match=r"no entries for 1\.2\.4"):
        release_notes("1.2.4", tmp_path)


@pytest.mark.parametrize(
    ("changelog", "error"),
    [
        ("## 1.0.0 - 2026-09-01\n\n- First.\n", "must start with"),
        ("## Unreleased\n\n## 1.0.0\n\n- First.\n", "no release date"),
        ("## Unreleased\n\n## 1.0 - 2026-09-01\n", "is no stable version"),
        ("## Unreleased\n\n### Improved\n\n- Faster.\n", "unknown change types"),
        ("## Unreleased\n\n### 🐛 Bug fixes\n\n- Faster.\n", "one line each"),
        ("## Unreleased\n\n- **Art:** faster.\n", "under a change type"),
        (
            (
                "## Unreleased\n\n### 🐛 Bug fixes\n\n"
                "- **Art:** faster.\n- **Art:** faster.\n"
            ),
            "repeats an entry",
        ),
        (
            "## Unreleased\n\n## 1.0.0 - 2026-09-01\n\n## 1.0.0 - 2026-09-01\n",
            r"more than one 1\.0\.0 section",
        ),
    ],
)
def test_a_malformed_changelog_is_refused(
    tmp_path: Path, changelog: str, error: str
) -> None:
    _write(tmp_path, "").write_text(changelog)

    with pytest.raises(ValueError, match=error):
        check(tmp_path)


def test_unreleased_entries_are_ordered_by_change_type_then_area(
    tmp_path: Path,
) -> None:
    changelog = _write(
        tmp_path,
        "### 🐛 Bug fixes\n\n- **Themes:** t.\n\n### 🚀 Features\n\n- **API:** api.\n"
        "- **Themes:** first.\n- **Art:** a.\n- **Themes:** second.\n\n",
    )
    with pytest.raises(ValueError, match="out of order"):
        check(tmp_path)

    check(tmp_path, fix=True)

    # Within an area, the order written stays; API entries come last; released
    # sections stay as written.
    assert changelog.read_text() == (
        "# Changelog\n\n## Unreleased\n\n### 🚀 Features\n\n- **Art:** a.\n"
        "- **Themes:** first.\n- **Themes:** second.\n- **API:** api.\n\n"
        "### 🐛 Bug fixes\n\n"
        "- **Themes:** t.\n\n" + RELEASED
    )
    check(tmp_path)


def test_an_incompatible_api_change_needs_an_api_changelog_line(tmp_path: Path) -> None:
    _write(tmp_path, "### 🐛 Bug fixes\n\n- **Sync:** A fix.\n\n")
    with pytest.raises(ValueError, match=r"add a - \*\*API:\*\* line"):
        require_api_entry(tmp_path, released="v1.0.0")

    # Named, but not as breaking.
    _write(tmp_path, "### 🌟 Enhancements\n\n- **API:** A new field.\n\n")
    with pytest.raises(ValueError, match="Breaking Changes"):
        require_api_entry(tmp_path, released="v1.0.0")

    _write(tmp_path, "### 🚨 Breaking Changes\n\n- **API:** IDs are smaller.\n\n")
    require_api_entry(tmp_path, released="v1.0.0")

    # The release commit moves the line under its version, until that is released.
    release("1.1.0", tmp_path, today=TODAY)
    require_api_entry(tmp_path, released="v1.0.0")
    with pytest.raises(ValueError, match="Breaking Changes"):
        require_api_entry(tmp_path, released="v1.1.0")
