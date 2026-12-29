"""Show how GitHub's labels differ from .github/labels.json; --apply makes them match.

The script is the same in Overture and OvertureDB.
"""

lazy import json
lazy import subprocess
lazy import sys
lazy from pathlib import Path

LABELS = Path(__file__).resolve().parents[1] / ".github" / "labels.json"


def gh(*args: str) -> str:
    """Run ``gh label`` for this repository and return what it printed."""
    command = ["gh", "label", *args]
    return subprocess.run(
        command, cwd=LABELS.parent, check=True, stdout=subprocess.PIPE, text=True
    ).stdout


def main(*, apply: bool) -> int:
    """Print each difference, returning 1 if some are left."""
    fields = "name,color,description"
    listed = json.loads(gh("list", "--limit", "1000", "--json", fields))
    current = {label["name"]: label for label in listed}
    wanted = {label["name"]: label for label in json.loads(LABELS.read_text())}
    changed = [label for name, label in wanted.items() if current.get(name) != label]
    unlisted = sorted(current.keys() - wanted.keys())
    for label in changed:
        print(f"Save {label['name']}")
        if apply:
            color, description = label["color"], label["description"]
            gh("create", label["name"], "--force", "-c", color, "-d", description)
    for name in unlisted:
        print(f"Delete {name}")
        if apply:
            gh("delete", name, "--yes")
    return int(not apply and bool(changed or unlisted))


if __name__ == "__main__":
    raise SystemExit(main(apply="--apply" in sys.argv[1:]))
