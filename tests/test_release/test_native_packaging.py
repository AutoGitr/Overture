"""Unit tests for native Linux target architecture detection and installer checks."""

lazy import importlib.util
lazy from pathlib import Path
lazy from types import ModuleType

lazy import pytest

ROOT = Path(__file__).resolve().parents[2]
BUILD_SCRIPT = ROOT / "packaging/linux/build.py"
INSTALL_SCRIPT = ROOT / "packaging/linux/install.sh"


def _load_build_module() -> ModuleType:
    spec = importlib.util.spec_from_file_location("native_linux_build", BUILD_SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize(
    ("machine", "expected"),
    [
        ("x86_64", ("x86_64", "x86_64")),
        ("amd64", ("x86_64", "x86_64")),
        ("aarch64", ("aarch64", "arm64")),
        ("arm64", ("aarch64", "arm64")),
        ("  ARM64 ", ("aarch64", "arm64")),
    ],
)
def test_target_architecture_maps_supported_linux_arches(
    machine: str, expected: tuple[str, str]
) -> None:
    module = _load_build_module()
    assert module.target_architecture(machine) == expected


@pytest.mark.parametrize("machine", ["", "armv7l", "riscv64", "ppc64le"])
def test_target_architecture_rejects_unsupported_arches(machine: str) -> None:
    module = _load_build_module()
    with pytest.raises(RuntimeError, match="Unsupported Linux target architecture"):
        module.target_architecture(machine)


def test_installer_checks_bundle_architecture() -> None:
    script = INSTALL_SCRIPT.read_text(encoding="utf-8")
    assert 'bundle_arch=$(<"$bundle/architecture")' in script
    assert "x86_64) host_arch=x86_64" in script
    assert "aarch64|arm64) host_arch=arm64" in script
