"""Keep workflow permissions, pins, checks and label references consistent."""

lazy import json
lazy import re
lazy import tomllib
lazy from pathlib import Path
lazy from typing import Any

lazy import yaml

ROOT = Path(__file__).resolve().parents[2]
#: The Renovate preset both repositories extend.
SHARED_RENOVATE = ".github/renovate-shared"


def renovate_config() -> dict[str, Any]:
    """Overture's Renovate config merged over the shared preset it extends."""
    own = json.loads((ROOT / ".github/renovate.json").read_text())
    shared = json.loads((ROOT / f"{SHARED_RENOVATE}.json").read_text())
    assert own["extends"] == [f"local>AutoGitr/Overture//{SHARED_RENOVATE}"]
    return {**shared, "packageRules": shared["packageRules"] + own["packageRules"]}


def test_the_container_builds_with_the_pinned_uv_python_and_bun() -> None:
    dockerfile = (ROOT / "Dockerfile").read_text()
    with (ROOT / "pyproject.toml").open("rb") as project_file:
        project = tomllib.load(project_file)
    uv = project["tool"]["uv"]["required-version"]
    python = (ROOT / ".python-version").read_text().strip()
    assert project["project"]["requires-python"] == f"=={python.rpartition('.')[0]}.*"
    package = json.loads((ROOT / "frontend/package.json").read_text())
    bun = package["packageManager"].removeprefix("bun@")
    assert package["engines"]["bun"] == bun
    # The interface shows the frontend's own version.
    assert package["version"] == project["project"]["version"]
    docs = json.loads((ROOT / "docs/package.json").read_text())
    assert docs["packageManager"] == package["packageManager"]
    assert docs["engines"]["bun"] == bun
    assert re.findall(r"(?m)^FROM astral/uv:([^@\s]+)@", dockerfile) == [uv]
    assert re.findall(r"(?m)^FROM python:([^-@\s]+)-slim@", dockerfile) == [python]
    assert re.findall(r"oven/bun:([^-@\s]+)-slim@", dockerfile) == [bun]


def test_each_job_names_its_permissions_and_runs_the_locked_dependencies() -> None:
    """Zizmor checks everything else a workflow must hold to."""
    for path in sorted((ROOT / ".github/workflows").glob("*.yml")):
        workflow = yaml.safe_load(path.read_text())
        # The repository's default token reads only; each job says what it needs.
        assert "permissions" not in workflow, path.name
        assert all("permissions" in job for job in workflow["jobs"].values()), path.name
        assert not re.search(r"uv run (?!--locked)", path.read_text()), path.name


def test_the_check_a_merge_requires_waits_for_every_ci_job() -> None:
    jobs = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())["jobs"]
    required = jobs.pop("ci-result")["needs"]
    assert sorted(required) == sorted(jobs)


def test_labels_in_templates_and_renovate_exist_in_manifest() -> None:
    labels = json.loads((ROOT / ".github/labels.json").read_text())
    names = {label["name"] for label in labels}
    assert len(names) == len(labels)

    for path in (ROOT / ".github/ISSUE_TEMPLATE").glob("*.yml"):
        form = yaml.safe_load(path.read_text())
        assert set(form.get("labels", [])) <= names

    renovate = renovate_config()
    assert set(renovate["labels"]) <= names
    assert set(renovate["vulnerabilityAlerts"]["labels"]) <= names
    for rule in renovate["packageRules"]:
        assert set(rule.get("addLabels", [])) <= names


def test_async_database_dependency_is_declared_and_locked() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())
    assert any(
        dependency.startswith("sqlalchemy[asyncio]==")
        for dependency in project["project"]["dependencies"]
    )
    lock = tomllib.loads((ROOT / "uv.lock").read_text())
    assert any(package["name"] == "greenlet" for package in lock["package"])


def test_the_contributor_guide_lives_only_in_the_docs() -> None:
    """GitHub's file points at the docs page, so the guide is written once."""
    pointer = (ROOT / ".github/CONTRIBUTING.md").read_text()
    assert "/overture/developer/contributing" in pointer
    assert pointer.count("\n") < 10
    assert (ROOT / "docs/overture/developer/contributing.md").is_file()
