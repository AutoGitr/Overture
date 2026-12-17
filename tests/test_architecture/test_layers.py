"""Which layer may import which, read from the code itself."""

lazy import ast
lazy from collections.abc import Iterator, Mapping
lazy from graphlib import TopologicalSorter
lazy from pathlib import Path

lazy import pytest

lazy import overture

ROOT = Path(overture.__file__).parent
PACKAGE = "overture"

#: The layers each layer may import, lowest first. Everything else is an
#: inversion: a new edge here is a design decision, made in review, not a side
#: effect. ``schemas`` are the contracts every adapter shares, so only the
#: rules above them (``services``) and the HTTP edge read both.
ALLOWED: dict[str, frozenset[str]] = {
    name: frozenset(allowed)
    for name, allowed in {
        "catalog_contract": (),
        "version": (),
        "runtime_paths": (),
        "domain": ("catalog_contract",),
        "utils": ("catalog_contract", "domain"),
        "collection_rules": ("domain", "utils"),
        "config": ("catalog_contract", "domain", "utils"),
        "db": ("catalog_contract", "collection_rules", "domain", "utils"),
        "repositories": ("catalog_contract", "db", "domain", "utils"),
        "schemas": ("catalog_contract", "collection_rules", "db", "domain", "utils"),
        "integrations": ("catalog_contract", "config", "domain", "schemas", "utils"),
        "media_servers": (
            "catalog_contract",
            "collection_rules",
            "config",
            "domain",
            "integrations",
            "schemas",
            "utils",
            "version",
        ),
        "ws": ("domain", "schemas", "utils"),
        "jobs": ("db", "domain", "schemas", "utils", "ws"),
        "services": (
            "catalog_contract",
            "collection_rules",
            "config",
            "db",
            "domain",
            "integrations",
            "jobs",
            "media_servers",
            "repositories",
            "schemas",
            "utils",
            "ws",
        ),
        # The HTTP edge: routers reach the application only through the
        # services ``dependencies`` resolves, never its infrastructure.
        "web": ("config", "services", "utils"),
        "dependencies": ("runtime", "services", "ws"),
        "routers": (
            "catalog_contract",
            "dependencies",
            "domain",
            "schemas",
            "services",
            "utils",
            "web",
            "ws",
        ),
        # The composition root and the entry points that start it.
        "runtime": (
            "config",
            "db",
            "domain",
            "integrations",
            "jobs",
            "media_servers",
            "runtime_paths",
            "schemas",
            "services",
            "utils",
            "version",
            "ws",
        ),
        "main": (
            "config",
            "dependencies",
            "routers",
            "runtime",
            "runtime_paths",
            "schemas",
            "services",
            "utils",
            "version",
            "web",
            "ws",
        ),
        "cli": (
            "config",
            "db",
            "domain",
            "main",
            "runtime",
            "runtime_paths",
            "services",
            "utils",
            "version",
        ),
        "__main__": ("cli",),
    }.items()
}

#: The one deliberate import cycle: table models name each other in their
#: relationships.
MODELS = "overture.db.models."

#: What opening or ending a transaction looks like.
TRANSACTION_CALLS = {"read_session", "write_session", "commit", "rollback"}


def _module_name(path: Path) -> str:
    parts = path.relative_to(ROOT.parent).with_suffix("").parts
    return ".".join(parts[:-1] if parts[-1] == "__init__" else parts)


def _sources() -> dict[str, tuple[Path, ast.Module]]:
    return {
        _module_name(path): (path, ast.parse(path.read_text(encoding="utf-8")))
        for path in ROOT.rglob("*.py")
        if "migrations" not in path.parts and "frontend" not in path.parts
    }


SOURCES = _sources()


def _layer(module: str) -> str:
    parts = module.split(".")
    return parts[1] if len(parts) > 1 else parts[0]


def _imports(tree: ast.Module, package: str = PACKAGE) -> Iterator[str]:
    """Every module of *package* a file imports, lazily, locally or at the top.

    Ruff refuses relative imports, so each names its module in full.
    """
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            yield from (
                alias.name for alias in node.names if alias.name.startswith(package)
            )
        elif isinstance(node, ast.ImportFrom):
            target = node.module or ""
            if target.startswith(package):
                yield target
                yield from (f"{target}.{alias.name}" for alias in node.names)


IMPORTS = {
    module: {
        target for target in _imports(tree) if target in SOURCES and target != module
    }
    for module, (_, tree) in SOURCES.items()
}


@pytest.mark.parametrize("layer", sorted(ALLOWED))
def test_each_layer_imports_only_what_it_may(layer: str) -> None:
    inversions = sorted(
        f"{module} -> {target}"
        for module, targets in IMPORTS.items()
        if _layer(module) == layer
        for target in targets
        if _layer(target) != layer
        and target != PACKAGE
        and _layer(target) not in ALLOWED[layer]
    )
    assert not inversions


#: The layers each framework may be imported in: the web framework at the
#: HTTP edge, the database toolkit below services. Every other layer works with
#: values, so it runs and tests without either.
FRAMEWORKS: dict[str, frozenset[str]] = {
    name: frozenset(layers)
    for name, layers in {
        "fastapi": ("dependencies", "main", "routers", "web", "ws"),
        "starlette": ("dependencies", "main", "routers", "web"),
        "sqlalchemy": ("db", "jobs", "repositories", "runtime", "services"),
        "sqlmodel": ("db", "jobs", "repositories", "runtime", "schemas", "services"),
        "uvicorn": ("cli",),
        "alembic": ("cli", "db"),
    }.items()
}
#: Modules outside a framework's layers that name it, each with why.
FRAMEWORK_EXCEPTIONS = {
    # It counts the database's errors among the expected failures of any work.
    ("overture.utils.failures", "sqlalchemy"),
}


def _frameworks(tree: ast.Module) -> Iterator[str]:
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            yield from (alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            yield node.module.split(".")[0]


def test_frameworks_stay_in_their_layers() -> None:
    outside = sorted(
        f"{module} imports {framework}"
        for module, (_, tree) in SOURCES.items()
        for framework in set(_frameworks(tree)) & set(FRAMEWORKS)
        if _layer(module) not in FRAMEWORKS[framework]
        and (module, framework) not in FRAMEWORK_EXCEPTIONS
    )
    assert outside == []
    assert all(
        framework in set(_frameworks(SOURCES[module][1]))
        for module, framework in FRAMEWORK_EXCEPTIONS
    ), "Remove an exception its module no longer needs"


#: The table modules a schema may import: SQLModel shares a table's field
#: declarations with the schema that reads it by inheritance. Services, not
#: schemas, read rows into responses.
SCHEMA_TABLE_BASES = frozenset({"overture.db.models.settings"})


def test_schemas_reach_the_database_only_for_shared_bases() -> None:
    reached = {
        target
        for module, targets in IMPORTS.items()
        if _layer(module) == "schemas"
        for target in targets
        if _layer(target) == "db"
    }
    assert reached == SCHEMA_TABLE_BASES


#: The layers that open and end transactions: services and job bookkeeping,
#: through the sessions ``db`` provides. Every other layer runs in a session it
#: is given, or none.
TRANSACTION_LAYERS = frozenset({"db", "jobs", "services"})


def test_transactions_belong_to_services() -> None:
    opened = {
        (_layer(module), f"{module}:{node.lineno} {node.attr}")
        for module, (_, tree) in SOURCES.items()
        for node in ast.walk(tree)
        if isinstance(node, ast.Attribute) and node.attr in TRANSACTION_CALLS
    }
    assert (
        sorted(found for layer, found in opened if layer not in TRANSACTION_LAYERS)
        == []
    )
    assert {layer for layer, _ in opened} >= TRANSACTION_LAYERS, (
        "Remove a layer that no longer opens transactions"
    )


def _cycles(graph: Mapping[str, set[str]]) -> list[set[str]]:
    """The strongly connected groups of a graph's nodes, by Tarjan's algorithm."""
    order: dict[str, int] = {}
    low: dict[str, int] = {}
    stack: list[str] = []
    found: list[set[str]] = []

    def visit(module: str) -> None:
        order[module] = low[module] = len(order)
        stack.append(module)
        for target in graph[module]:
            if target not in order:
                visit(target)
                low[module] = min(low[module], low[target])
            elif target in stack:
                low[module] = min(low[module], order[target])
        if low[module] == order[module]:
            group = {stack.pop()}
            while module not in group:
                group.add(stack.pop())
            if len(group) > 1:
                found.append(group)

    for module in graph:
        if module not in order:
            visit(module)
    return found


def test_modules_import_each_other_in_one_direction() -> None:
    cycles = [
        sorted(group)
        for group in _cycles(IMPORTS)
        if not all(module.startswith(MODELS) for module in group)
    ]
    assert not cycles


def _part(module: str) -> str:
    """The package or module of its layer that a module belongs to."""
    return ".".join(module.split(".")[:3])


def test_the_parts_of_a_layer_import_each_other_in_one_direction() -> None:
    """Each package of a layer has its own place, as the layers do.

    A package that both serves and uses another mixes two levels: the shared
    rules move down into a package of their own.
    """
    parts: dict[str, set[str]] = {_part(module): set() for module in IMPORTS}
    for module, targets in IMPORTS.items():
        parts[_part(module)] |= {
            _part(target)
            for target in targets
            if _layer(target) == _layer(module) and _part(target) != _part(module)
        }
    assert [sorted(group) for group in _cycles(parts)] == []


def test_every_top_level_module_has_a_declared_layer() -> None:
    assert {_layer(module) for module in SOURCES} - {PACKAGE} == set(ALLOWED)


def test_layers_import_each_other_in_one_direction() -> None:
    """The allowed edges form no cycle, so each layer has its place in the order."""
    TopologicalSorter(ALLOWED).prepare()


def test_every_allowed_edge_is_used() -> None:
    """An edge no module takes is removed, so the map says what the code does."""
    used = {
        (_layer(module), _layer(target))
        for module, targets in IMPORTS.items()
        for target in targets
    }
    assert (
        sorted(
            f"{layer} -> {allowed}"
            for layer, allowed_layers in ALLOWED.items()
            for allowed in allowed_layers
            if (layer, allowed) not in used
        )
        == []
    )


# The tests are laid out like the code they test, and stand on their own: a
# test folder names the layer it tests, and tests share code through
# ``tests/helpers`` and fixtures through a ``conftest.py``, never by importing
# another test module, which ties one module's tests to another's internals.
TESTS = Path(__file__).resolve().parents[1]
#: Folders of tests that cross layers, each with what it tests.
SUITES = {
    "test_app": "the application as it starts, serves and stops",
    "test_architecture": "the rules the code is held to",
    "test_auth": "signing in and what each credential reaches",
    "test_contracts": "the API and event contracts against the code",
    "test_release": "what a release ships, and its budgets",
    "test_routes": "the HTTP API through the routers",
    "test_security": "the guards against hostile input",
}
#: Folders that hold no tests of their own.
SUPPORT = {"benchmarks", "fixtures", "helpers", "__pycache__"}


def test_every_test_folder_names_a_layer_or_a_suite() -> None:
    folders = {path.name for path in TESTS.iterdir() if path.is_dir()} - SUPPORT
    layers = {f"test_{layer}" for layer in ALLOWED}
    assert sorted(folders - layers - set(SUITES)) == []
    assert sorted(set(SUITES) - folders) == [], "Remove a suite that has no folder"


def test_service_tests_are_grouped_by_the_package_they_test() -> None:
    packages = {path.name for path in (ROOT / "services").iterdir() if path.is_dir()}
    folders = {
        path.name
        for path in (TESTS / "test_services").iterdir()
        if path.is_dir() and path.name != "__pycache__"
    }
    assert sorted(folders - packages) == []


def test_no_test_module_imports_another() -> None:
    imported = sorted(
        f"{path.relative_to(TESTS)}: {module}"
        for path in TESTS.rglob("*.py")
        for module in _imports(ast.parse(path.read_text(encoding="utf-8")), "tests")
        if module.startswith("tests.test_")
    )
    assert imported == []
