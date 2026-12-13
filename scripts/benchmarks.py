"""Measure Overture's speed and size, save the run and compare it with another.

Never run in CI: timings depend on the machine, so a run is only compared with
one from the same machine. Each run times the backend's workloads
(``tests/benchmarks``) and the frontend's (``frontend/src/test/bench``), and
measures the compressed bundle, then saves every figure to
``.benchmarks/<name>.json`` and prints how each moved against the run before,
or against ``--against``. Every figure is lower-is-better.

    uv run python -m scripts.benchmarks --save before
    # change something
    uv run python -m scripts.benchmarks --against before
"""

lazy import argparse
lazy import json
lazy import os
lazy import subprocess
lazy import sys
lazy import tempfile
lazy from datetime import UTC, datetime
lazy from pathlib import Path
lazy from typing import Any

ROOT = Path(__file__).resolve().parents[1]
FRONTEND = ROOT / "frontend"
RESULTS = ROOT / ".benchmarks"
PARTS = ("backend", "frontend", "bundle")

#: A move smaller than this share of the earlier figure is noise.
NOISE = 0.05

type Figures = dict[str, float]


def _run(
    command: list[str], cwd: Path, environment: dict[str, str] | None = None
) -> None:
    subprocess.run(command, cwd=cwd, env=environment, check=True)


def _backend(scratch: Path, scale: float) -> Figures:
    report = scratch / "backend.json"
    _run(
        [
            "uv",
            "run",
            "pytest",
            "tests/benchmarks",
            "-p",
            "no:xdist",
            "--benchmark-only",
            f"--benchmark-json={report}",
        ],
        ROOT,
        {**os.environ, "OVERTURE_BENCHMARK_SCALE": str(scale)},
    )
    figures: Figures = {}
    for benchmark in json.loads(report.read_text())["benchmarks"]:
        name = benchmark["name"].removeprefix("test_")
        figures[f"backend/{name} ms"] = benchmark["stats"]["median"] * 1000
        for key, value in benchmark["extra_info"].items():
            unit = key.rpartition("_")[2]
            if unit in {"mb", "kb"}:
                figures[
                    f"backend/{name} {key.removesuffix(f'_{unit}')} {unit.upper()}"
                ] = value
    return figures


def _frontend(scratch: Path) -> Figures:
    report = scratch / "frontend.json"
    _run(
        [
            "bunx",
            "vitest",
            "bench",
            "--run",
            "--reporter=default",
            "--reporter=json",
            f"--outputFile.json={report}",
        ],
        FRONTEND,
    )
    return {
        f"frontend/{benchmark['name']}: {task['name']} ms": task["latency"]["p50"]
        for file in json.loads(report.read_text())["testResults"]
        for test in file["assertionResults"]
        for benchmark in test["benchmarks"]
        for task in benchmark["tasks"]
    }


def _bundle() -> Figures:
    _run(["bun", "run", "build"], FRONTEND)
    measured = subprocess.run(
        ["bun", "scripts/check-bundle.ts", "--json"],  # ruff: ignore[start-process-with-partial-path] -- Bun from PATH
        cwd=FRONTEND,
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    return {f"bundle/{name} gzip KB": kb for name, kb in json.loads(measured).items()}


def _compare(run: dict[str, Any], earlier: dict[str, Any], name: str) -> None:
    if run["scale"] != earlier["scale"]:
        sys.exit(f"{name} ran at scale {earlier['scale']}; this run at {run['scale']}.")
    print(f"\nAgainst {name} ({earlier['at']}):")
    width = max(map(len, run["figures"]))
    for key, value in run["figures"].items():
        before = earlier["figures"].get(key)
        if before is None:
            print(f"  {key:<{width}}  {value:>10.2f}  (new)")
            continue
        change = (value - before) / before if before else 0.0
        verdict = "" if abs(change) < NOISE else ("worse" if change > 0 else "better")
        figures = f"{before:>10.2f} → {value:>10.2f}"
        print(f"  {key:<{width}}  {figures}  {change:+7.1%}  {verdict}")


def main() -> None:
    """Measure, save the run and compare it with the one named or the latest."""
    parser = argparse.ArgumentParser(
        description="Measure Overture's speed and size, and compare two runs."
    )
    parser.add_argument("--save", help="name the run (default: its time)")
    parser.add_argument(
        "--against", help="compare with this saved run (default: the latest)"
    )
    parser.add_argument(
        "--only", choices=PARTS, action="append", help="measure only this part"
    )
    parser.add_argument(
        "--scale",
        type=float,
        default=1.0,
        help="multiply every backend workload's size, such as 0.1 for a quick look",
    )
    arguments = parser.parse_args()

    earlier = sorted(RESULTS.glob("*.json"), key=lambda path: path.stat().st_mtime)
    against = earlier[-1] if earlier else None
    if arguments.against:
        against = RESULTS / f"{arguments.against}.json"
        if not against.exists():
            sys.exit(f"No saved run named {arguments.against} in {RESULTS}.")

    parts = arguments.only or PARTS
    figures: Figures = {}
    with tempfile.TemporaryDirectory() as scratch:
        if "backend" in parts:
            figures |= _backend(Path(scratch), arguments.scale)
        if "frontend" in parts:
            figures |= _frontend(Path(scratch))
    if "bundle" in parts:
        figures |= _bundle()

    at = datetime.now(UTC)
    run = {"at": at.isoformat(), "scale": arguments.scale, "figures": figures}
    RESULTS.mkdir(exist_ok=True)
    saved = RESULTS / f"{arguments.save or at.strftime('%Y%m%dT%H%M%SZ')}.json"
    saved.write_text(json.dumps(run, indent=2) + "\n")
    print(f"\nSaved {saved.relative_to(ROOT)}.")
    if against is not None and against != saved:
        _compare(run, json.loads(against.read_text()), against.stem)


if __name__ == "__main__":
    main()
