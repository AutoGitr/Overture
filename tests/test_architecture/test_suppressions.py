"""Every suppressed check says why it does not apply.

A suppression names its rule and its reason, after ``--`` on its line, so a
reader can tell whether it still holds. Generated code, which no one edits, is
left out.
"""

lazy import re
lazy from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
#: The suppressions of Ruff, Pyright, ty, ESLint, TypeScript and Svelte.
SUPPRESSION = re.compile(
    r"#\s*(?:noqa\b|ruff:\s*(?:file-)?ignore\b|ruff:\s*disable\b)|#\s*(?:pyright|ty):\s*ignore|eslint-disable|@ts-(?:expect-error|ignore)"
    r"|svelte-ignore"
)
SOURCES = {
    "src/overture": "*.py",
    "scripts": "*.py",
    "tests": "*.py",
    "typings": "*.pyi",
    "frontend/src": "*.[ts][sv]*",
    "frontend/scripts": "*.ts",
}
GENERATED = ("frontend/src/generated/", "src/overture/frontend/")


def _unexplained(path: Path) -> list[str]:
    lines = path.read_text(encoding="utf-8").splitlines()
    return [
        f"{path.relative_to(ROOT)}:{number}"
        for number, line in enumerate(lines, 1)
        if (match := SUPPRESSION.search(line)) and " -- " not in line[match.start() :]
    ]


def test_every_suppression_says_why() -> None:
    paths = [
        path
        for folder, pattern in SOURCES.items()
        for path in (ROOT / folder).rglob(pattern)
        if path.suffix in {".py", ".pyi", ".ts", ".svelte", ".js"}
        and not str(path.relative_to(ROOT)).startswith(GENERATED)
        # This file names the suppressions it looks for.
        and path != Path(__file__).resolve()
    ]
    assert len(paths) > 500
    unexplained = [line for path in paths for line in _unexplained(path)]
    assert unexplained == [], "Say why after `--`"
