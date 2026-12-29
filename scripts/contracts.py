"""Generate every file written from the backend's own definitions.

This is the one entry point: the OpenAPI schema, the settings defaults, the
documentation's collection tables, and (through Bun) the client generated from
the schema.
"""

lazy import argparse
lazy import json
lazy import os
lazy import subprocess
lazy import sys
lazy from collections.abc import Callable
lazy from pathlib import Path
lazy from typing import Any

lazy from overture.config import Settings
lazy from overture.main import create_app
lazy from overture.runtime import RuntimeServices
lazy from scripts.generate_collection_tables import render_collection_tables
lazy from scripts.generate_settings_defaults import render_settings_defaults

ROOT_DIR = Path(__file__).resolve().parents[1]
FRONTEND_DIR = ROOT_DIR / "frontend"
#: Rendering the OpenAPI schema boots the app, which validates configuration.
#: Placeholders shaped to satisfy validation and nothing more: this build step
#: never talks to a media server.
BUILD_ENVIRONMENT = frozendict(
    {
        "APP_PASSWORD_HASH": (
            "$argon2id$v=19$m=19456,t=2,p=1$Y96qqNb5fWisYsjxPJH7rw$"
            "tmT2xh96T8fz3H2p6jD3VzxKyFZzHeUFucJGxjvSlM0"
        ),
        "MEDIA_SERVERS": "Plex",
        "MEDIA_SERVER_PLEX_TYPE": "plex",
        "MEDIA_SERVER_PLEX_URL": "http://127.0.0.1:32400",
        "MEDIA_SERVER_PLEX_API_KEY": "x" * 32,
    }
)


def render_openapi_schema() -> str:
    """Render the FastAPI OpenAPI schema as stable JSON text."""
    schema: dict[str, Any] = create_app(RuntimeServices(Settings())).openapi()
    return f"{json.dumps(schema, sort_keys=True, indent=2)}\n"


#: Each generated file and what renders it.
OUTPUTS: tuple[tuple[Path, Callable[[], str]], ...] = (
    (ROOT_DIR / "openapi" / "overture.json", render_openapi_schema),
    (FRONTEND_DIR / "src" / "generated" / "settings.ts", render_settings_defaults),
    (
        ROOT_DIR / "docs" / "overture" / "reference" / "_collection-tables.md",
        render_collection_tables,
    ),
)


def _contents() -> dict[Path, bytes]:
    """Every generated file, as it is on disk."""
    client = FRONTEND_DIR / "src" / "generated" / "rest"
    paths = [path for path, _ in OUTPUTS] + [*client.rglob("*")]
    return {path: path.read_bytes() for path in paths if path.is_file()}


def _generate() -> None:
    for path, render in OUTPUTS:
        path.write_text(render(), encoding="utf-8", newline="\n")
    subprocess.run(
        ["bun", "run", "openapi-ts", "--silent"],  # ruff: ignore[start-process-with-partial-path] -- Bun from PATH
        cwd=FRONTEND_DIR,
        check=True,
    )


def main() -> int:
    """Write the generated contracts; with ``--check``, fail if that changed one."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check", action="store_true", help="Fail when a file was stale."
    )
    args = parser.parse_args()
    for name, value in BUILD_ENVIRONMENT.items():
        os.environ.setdefault(name, value)

    before = _contents()
    _generate()
    after = _contents()
    stale = [
        path
        for path in sorted(before.keys() | after.keys())
        if before.get(path) != after.get(path)
    ]
    for path in stale:
        print(f"Regenerated {path.relative_to(ROOT_DIR)}", file=sys.stderr)
    return int(args.check and bool(stale))


if __name__ == "__main__":
    raise SystemExit(main())
