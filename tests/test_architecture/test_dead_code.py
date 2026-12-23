"""No function, method, class, constant or import is left that nothing uses.

Consolidating two copies into one leaves the losing copy behind unless
something notices. Vulture reads the code for names nothing refers to; the
kinds of finding here are the ones that mean dead code, not fields and
settings, which frameworks read by name.
"""

lazy import ast
lazy import re
lazy from collections import Counter
lazy from pathlib import Path

lazy import vulture

ROOT = Path(__file__).resolve().parents[2]
#: The kinds of finding that mean code nothing runs.
DEAD = frozenset(
    {"function", "method", "class", "property", "import", "unreachable_code"}
)
#: Decorators that hand a function to a framework, which calls it by itself.
FRAMEWORK_DECORATORS = [
    "@router.*",
    "@*_router.*",
    "@field_validator",
    "@model_validator",
    "@computed_field",
    "@override",
]
#: Names used where vulture cannot see, each with where and why.
USED_UNSEEN = {
    # The migrations call it, which are not read here.
    "auto_string": "migrations/versions/*.py",
    # OvertureDB runs the vendored catalog contract with these.
    "validate_entries": "OvertureDB's scripts/catalog.py",
    "dump_catalog": "OvertureDB's scripts/catalog.py",
    "dump_presets": "OvertureDB's scripts/catalog.py",
    "preset_repo_path": "OvertureDB's scripts/catalog.py",
    "preset_image_url": "OvertureDB's scripts/preset_contribution.py",
    "ART_HOSTS": "OvertureDB's tests",
    "YEAR_RANGE": "OvertureDB's scripts/import_themerrdb.py",
    "TITLE_MAX_LENGTH": "OvertureDB's scripts/import_themerrdb.py",
    # Seams that let tests run a scheduled job, or wait for one, at once.
    "trigger_job": "tests of scheduled jobs",
    "wait_for_pending_runs": "tests of saved schedules",
}


def test_nothing_is_left_unused() -> None:
    scan = vulture.Vulture(
        ignore_names=list(USED_UNSEEN), ignore_decorators=FRAMEWORK_DECORATORS
    )
    scan.scavenge(
        [str(ROOT / "src/overture"), str(ROOT / "scripts")],
        exclude=["*/migrations/versions/*"],
    )
    unused = [
        f"{Path(item.filename).relative_to(ROOT)}:{item.first_lineno} {item.message}"
        for item in scan.get_unused_code(min_confidence=60)
        if item.typ in DEAD
    ]
    assert unused == [], "Remove what nothing uses, or name why it is used"


def _constants(module: ast.Module) -> list[str]:
    """Name the constants, loggers and type aliases *module* defines."""
    names: list[str] = []
    for node in module.body:
        match node:
            case (
                ast.Assign(targets=[ast.Name(id=name)])
                | ast.AnnAssign(target=ast.Name(id=name))
                | ast.TypeAlias(name=ast.Name(id=name))
            ):
                names.append(name)
            case _:
                pass
    return names


def test_no_module_constant_is_left_unused() -> None:
    """Vulture takes a name for used once any module uses one of that name."""
    sources = {
        path.relative_to(ROOT): path.read_text(encoding="utf-8")
        for folder in ("src/overture", "scripts")
        for path in (ROOT / folder).rglob("*.py")
        if "versions" not in path.parts
    }
    words = {path: Counter(re.findall(r"\w+", text)) for path, text in sources.items()}
    everywhere = sum(words.values(), Counter[str]())
    unused = [
        f"{path} {name}"
        for path, text in sources.items()
        for name in _constants(ast.parse(text))
        if name not in USED_UNSEEN | {"__all__": ""}
        and (words[path] if name.startswith("_") or name == "logger" else everywhere)[
            name
        ]
        == 1
    ]
    assert unused == [], "Remove what nothing uses, or name why it is used"
