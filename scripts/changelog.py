"""Check and order the changelog, and move its unreleased entries under a release."""

lazy import argparse
lazy import re
lazy from datetime import UTC, date, datetime
lazy from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_SEMVER = re.compile(r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$")
CHANGELOG = ".github/CHANGELOG.md"
#: What a breaking change is filed under: one that asks something of the reader.
BREAKING = "🚨 Breaking Changes"
#: The sections a release's entries are grouped under, in order: Immich's, less
#: Translations, which Overture has none of.
CHANGE_TYPES = (
    BREAKING,
    "🫥 Deprecated Changes",
    "🔒 Security",
    "🚀 Features",
    "🌟 Enhancements",
    "🐛 Bug fixes",
    "📚 Documentation",
)
_UNRELEASED = "Unreleased"
_CHANGELOG_SECTION = re.compile(r"(?m)^## (\S+)(?: - (\d{4}-\d{2}-\d{2}))?$")
_CHANGELOG_GROUP = re.compile(r"(?m)^### (.+)$")
_CHANGELOG_ENTRY = re.compile(r"(?m)^- \S")
#: An unreleased entry: one line naming its area, then a sentence.
_UNRELEASED_ENTRY = re.compile(r"- \*\*(?P<area>[^*:]+):\*\* \S.*\.")


def _sections(root: Path) -> dict[str, str]:
    """Return each changelog section's body by version, starting with Unreleased."""
    text = (root / CHANGELOG).read_text()
    matches = list(_CHANGELOG_SECTION.finditer(text))
    if not matches or matches[0].group(1) != _UNRELEASED or matches[0].group(2):
        raise ValueError(f"{CHANGELOG} must start with a ## {_UNRELEASED} section")
    ends = [match.start() for match in matches[1:]] + [len(text)]
    sections: dict[str, str] = {}
    for match, end in zip(matches, ends, strict=True):
        name, released = match.groups()
        if name in sections:
            raise ValueError(f"{CHANGELOG} has more than one {name} section")
        if name != _UNRELEASED:
            if not _SEMVER.fullmatch(name):
                raise ValueError(f"{CHANGELOG} section {name!r} is no stable version")
            if released is None:
                raise ValueError(f"{CHANGELOG} section {name} has no release date")
        body = text[match.end() : end].strip()
        unknown = set(_CHANGELOG_GROUP.findall(body)) - set(CHANGE_TYPES)
        if unknown:
            raise ValueError(
                f"{CHANGELOG} section {name} has unknown change types: "
                + ", ".join(sorted(unknown))
            )
        sections[name] = body
    return sections


def _unreleased_groups(body: str) -> dict[str, list[str]]:
    """The Unreleased section's entries by change type, as written.

    Raises:
        ValueError: When an entry is not one line naming its area, or repeats.
    """
    groups: dict[str, list[str]] = {}
    group: list[str] | None = None
    for line in body.splitlines():
        if heading := _CHANGELOG_GROUP.fullmatch(line):
            group = groups.setdefault(heading.group(1), [])
        elif line.strip():
            if group is None or not _UNRELEASED_ENTRY.fullmatch(line):
                raise ValueError(
                    f"{CHANGELOG} {_UNRELEASED} entries are one line each, "
                    f"under a change type, as '- **Area:** What changed.': {line}"
                )
            if line in group:
                raise ValueError(f"{CHANGELOG} repeats an entry: {line}")
            group.append(line)
    return groups


def _ordered_unreleased(body: str) -> str:
    """The Unreleased section in order, or why it cannot be.

    Change types follow :data:`CHANGE_TYPES`, and each one's entries are
    grouped by area alphabetically, keeping the order written within an area,
    which puts what matters most first. API entries come last, after what
    everyone running Overture notices.
    """
    groups = _unreleased_groups(body)

    def area(entry: str) -> tuple[bool, str]:
        match = _UNRELEASED_ENTRY.fullmatch(entry)
        name: str = match.group("area").casefold() if match else ""
        return name == "api", name

    return "\n\n".join(
        f"### {name}\n\n" + "\n".join(sorted(groups[name], key=area))
        for name in CHANGE_TYPES
        if groups.get(name)
    )


def check(root: Path = ROOT, *, fix: bool = False) -> None:
    """Refuse a malformed changelog, or one whose unreleased entries are unordered.

    With *fix*, the entries are put in the order :func:`_ordered_unreleased`
    gives instead.

    Raises:
        ValueError: What is wrong with it.
    """
    body = _sections(root)[_UNRELEASED]
    if (ordered := _ordered_unreleased(body)) == body:
        return
    if not fix:
        raise ValueError(
            f"{CHANGELOG} {_UNRELEASED} is out of order; run "
            "'uv run python -m scripts.changelog --format'"
        )
    path = root / CHANGELOG
    path.write_text(path.read_text().replace(body, ordered, 1), newline="\n")


def require_api_entry(root: Path = ROOT, *, released: str) -> None:
    """Refuse an incompatible API change the changelog does not call breaking.

    A release commit has moved the entries under its version, the newest one,
    whose section counts until *released*, the latest release's tag, is it.

    Raises:
        ValueError: When no unreleased ``**API:**`` entry is under
            :data:`BREAKING`.
    """
    sections = _sections(root)
    unreleased = [sections.pop(_UNRELEASED)]
    if (newest := next(iter(sections), None)) and released != f"v{newest}":
        unreleased.append(sections[newest])
    if not any(
        entry.startswith("- **API:**")
        for body in unreleased
        for entry in _unreleased_groups(body).get(BREAKING, [])
    ):
        raise ValueError(
            f"The API changes incompatibly; add a - **API:** line under "
            f"### {BREAKING} in ## {_UNRELEASED} of {CHANGELOG} saying what "
            "clients must change"
        )


def release_notes(version: str, root: Path = ROOT) -> str:
    """Return the changelog's notes for *version*.

    Raises:
        ValueError: The changelog has no entries for *version*.
    """
    notes = _sections(root).get(version, "")
    if not _CHANGELOG_ENTRY.search(notes):
        raise ValueError(f"{CHANGELOG} has no entries for {version}")
    return notes


def release(version: str, root: Path = ROOT, *, today: date) -> None:
    """Move the unreleased entries under *version*.

    Raises:
        ValueError: It is released already, or nothing is unreleased.
    """
    sections = _sections(root)
    if version in sections:
        raise ValueError(f"{CHANGELOG} already has a {version} section")
    if not _CHANGELOG_ENTRY.search(sections[_UNRELEASED]):
        raise ValueError(f"{CHANGELOG} has no unreleased entries")
    path = root / CHANGELOG
    heading = f"## {_UNRELEASED}"
    path.write_text(
        path.read_text().replace(
            heading, f"{heading}\n\n## {version} - {today.isoformat()}", 1
        ),
        newline="\n",
    )


def main() -> int:
    """Check the changelog, or do what the arguments ask, returning the exit status."""
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group()
    action.add_argument(
        "--format",
        action="store_true",
        help="order the unreleased entries by change type and area",
    )
    action.add_argument(
        "--release", metavar="VERSION", help="move the unreleased entries under VERSION"
    )
    action.add_argument(
        "--notes", metavar="VERSION", help="print the entries of VERSION"
    )
    action.add_argument(
        "--require-api-entry",
        metavar="TAG",
        help="fail unless an entry since this release names a breaking API change",
    )
    args = parser.parse_args()
    try:
        if args.release is not None:
            release(args.release, today=datetime.now(UTC).date())
        elif args.notes is not None:
            print(release_notes(args.notes))
        elif args.require_api_entry is not None:
            require_api_entry(released=args.require_api_entry)
        else:
            check(fix=args.format)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
