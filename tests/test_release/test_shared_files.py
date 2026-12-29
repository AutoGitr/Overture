"""What Overture and OvertureDB share stays the same on both sides.

Every file or setting the two repositories share is listed here, so one table
says what must match. The catalog contract is checked byte for byte by
``scripts.catalog_contract --check`` instead, which also copies it.

OvertureDB is read from ``OVERTUREDB_DIR`` or beside this checkout. Without
it these tests skip, unless ``OVERTURE_REQUIRE_SIBLING`` is set, as CI sets it
where OvertureDB is checked out.
"""

lazy import json
lazy import os
lazy import tomllib
lazy from pathlib import Path

lazy import pytest
lazy import yaml

lazy from overture.catalog_contract.contract import PRESET_ISSUE_FORM
lazy from overture.domain import PresetCategory
lazy from scripts.check_presets import published

ROOT = Path(__file__).resolve().parents[2]
#: The Renovate preset both repositories extend.
SHARED_RENOVATE = ".github/renovate-shared"


@pytest.fixture
def overturedb() -> Path:
    """The OvertureDB checkout."""
    path = Path(os.environ.get("OVERTUREDB_DIR", ROOT.parent / "OvertureDB"))
    if not (path / "schema").is_dir():
        message = f"OvertureDB is not checked out at {path}"
        if os.environ.get("OVERTURE_REQUIRE_SIBLING"):
            pytest.fail(message)
        pytest.skip(message)
    return path


def test_every_overture_label_is_overturedbs_too(overturedb: Path) -> None:
    """OvertureDB adds labels of its own, such as contribution kinds."""
    path = ".github/labels.json"
    theirs = {
        label["name"]: label for label in json.loads((overturedb / path).read_text())
    }
    for label in json.loads((ROOT / path).read_text()):
        assert theirs.get(label["name"]) == label


def test_overturedb_takes_every_renovate_rule_from_the_shared_preset(
    overturedb: Path,
) -> None:
    renovate = json.loads((overturedb / ".github/renovate.json").read_text())
    assert renovate["extends"] == [f"github>AutoGitr/Overture//{SHARED_RENOVATE}"]
    assert set(renovate) <= {"$schema", "description", "extends"}


def test_shared_tool_settings_match(overturedb: Path) -> None:
    ours = tomllib.loads((ROOT / "pyproject.toml").read_text())["tool"]
    theirs = tomllib.loads((overturedb / "pyproject.toml").read_text())["tool"]
    for key in ("target-version", "line-length", "indent-width", "format"):
        assert theirs["ruff"][key] == ours["ruff"][key], key
    for key in ("preview", "explicit-preview-rules", "select"):
        assert theirs["ruff"]["lint"][key] == ours["ruff"]["lint"][key], key
    for key in (
        "typeCheckingMode",
        "pythonVersion",
        "pythonPlatform",
        "reportUnnecessaryTypeIgnoreComment",
        "reportImplicitOverride",
        "reportPropertyTypeMismatch",
        "reportUninitializedInstanceVariable",
        "reportImportCycles",
    ):
        assert theirs["pyright"][key] == ours["pyright"][key], key
    for key in ("environment", "analysis", "rules"):
        assert theirs["ty"][key] == ours["ty"][key], key
    for key in ("minversion", "strict", "filterwarnings", "verbosity_subtests"):
        assert theirs["pytest"][key] == ours["pytest"][key], key


def test_every_overturedb_preset_is_one_overture_can_add(overturedb: Path) -> None:
    presets = sorted((overturedb / "data/presets").glob("*.json"))
    assert presets
    for path in presets:
        text = path.read_text()
        assert json.loads(text)["preset"]["id"] == path.stem
        assert published(text)[0] == text, path.name


def test_overturedbs_preset_form_offers_every_category(overturedb: Path) -> None:
    form = yaml.safe_load(
        (overturedb / ".github/ISSUE_TEMPLATE" / PRESET_ISSUE_FORM).read_text()
    )
    fields = {field["id"]: field for field in form["body"] if "id" in field}
    options = fields["category"]["attributes"]["options"]
    assert options == [category.value for category in PresetCategory]
