"""Every release's database upgrades, keeping every row valid, and Overture starts.

The databases under ``tests/fixtures/databases/`` were written by each release's
own code (``scripts/release_database.py``), so they hold what Overture stores
rather than what a test author pictured.
"""

lazy import sqlite3
lazy from contextlib import closing
lazy from pathlib import Path

lazy import pytest
lazy from sqlmodel import CheckConstraint, select

lazy from overture.config import Settings
lazy from overture.db import metadata
lazy from overture.db.session import Database
lazy from overture.db.tables import table_models
lazy from overture.domain import CopyState
lazy from overture.runtime import RuntimeServices
lazy from overture.runtime_paths import database_path
lazy from overture.utils.threads import owned_thread
lazy from overture.version import APP_VERSION
lazy from scripts.release_database import VARIANTS, write


def _release(path: Path) -> tuple[tuple[int, ...], str]:
    """A database's release, as numbers to order by, and its variant."""
    version, variant = path.name.removesuffix(".sql").rsplit(".", 1)
    return tuple(int(part) for part in version[1:].split(".")), variant


RELEASES = sorted(
    (Path(__file__).parents[1] / "fixtures" / "databases").glob("v*.sql"),
    key=_release,
)


def test_every_release_has_each_database_and_the_current_one_too() -> None:
    written = {_release(path) for path in RELEASES}
    versions = {version for version, _ in written}
    current = tuple(int(part) for part in APP_VERSION.split("."))
    assert current in versions, (
        "Run `uv run python -m scripts.release_database`; "
        "scripts/release.sh does it for each release"
    )
    assert written == {
        (version, variant) for version in versions for variant in VARIANTS
    }


def test_the_current_code_writes_a_row_to_every_table(tmp_path: Path) -> None:
    write(tmp_path / "current")

    for variant in VARIANTS:
        path = tmp_path / f"{variant}.db"
        _restore(tmp_path / f"current.{variant}.sql", path)
        counts = _row_counts(path)
        assert counts.keys() == {table.name for table in metadata.sorted_tables}
        assert [name for name, count in counts.items() if not count] == []


def _restore(release: Path, path: Path) -> None:
    with closing(sqlite3.connect(path)) as connection:
        connection.executescript(release.read_text(encoding="utf-8"))


#: What an upgrade may forget: past runs, and the notification rules of releases
#: that named runs otherwise.
FORGOTTEN = {
    "job_log_lines",
    "job_results",
    "job_runs",
    "notification_rules",
}


def _row_counts(path: Path) -> dict[str, int]:
    """Count the rows of each table the models declare that the database has."""
    with closing(sqlite3.connect(path)) as connection:
        stored = {
            name
            for (name,) in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
        return {
            table.name: connection.execute(
                f"SELECT count(*) FROM {table.name}"  # ruff: ignore[suspicious-sql-string-construction] -- the metadata's own table
            ).fetchone()[0]
            for table in metadata.sorted_tables
            if table.name in stored
        }


def _broken_checks(path: Path) -> list[str]:
    """Name each CHECK constraint a stored row breaks, as the models declare them."""
    with closing(sqlite3.connect(path)) as connection:
        return [
            f"{table.name}.{constraint.name}"
            for table in metadata.sorted_tables
            for constraint in table.constraints
            if isinstance(constraint, CheckConstraint)
            and connection.execute(
                f"SELECT count(*) FROM {table.name} "  # ruff: ignore[suspicious-sql-string-construction] -- the metadata's own table and constraint
                f"WHERE NOT ({constraint.sqltext})"
            ).fetchone()
            != (0,)
        ]


def _make_startable(path: Path) -> None:
    """Replace what no release stores: placeholders for a time and a run's summary."""
    with closing(sqlite3.connect(path)) as connection:
        connection.executescript(
            "PRAGMA foreign_keys = ON;"
            "UPDATE saved_schedules SET cron_expression = '0 0 * * *';"
            "DELETE FROM job_runs;"
        )


@pytest.mark.parametrize(
    "release", RELEASES, ids=lambda path: path.name.removesuffix(".sql")
)
async def test_a_release_database_upgrades_keeps_its_rows_and_starts(
    release: Path, tmp_path: Path, app_config: Settings
) -> None:
    path = database_path(tmp_path)
    await owned_thread(_restore, release, path)
    before = await owned_thread(_row_counts, path)
    database = Database(f"sqlite+aiosqlite:///{path}")
    try:
        # Starting migrates the database to the current schema, as it does
        # for anyone upgrading; the release being made is already there.
        await database.initialize()
        async with database.read_session() as session:
            for model in table_models():
                # Loading builds every row as the current models read it.
                (await session.exec(select(model))).unique().all()
    finally:
        await database.close()
    after = await owned_thread(_row_counts, path)
    assert [
        name
        for name, count in before.items()
        if name not in FORGOTTEN and after[name] < count
    ] == []
    assert await owned_thread(_broken_checks, path) == []

    await owned_thread(_make_startable, path)
    runtime = RuntimeServices(app_config, config_dir=tmp_path)
    try:
        await runtime.start()
        # What the defaults were when a copy was last synced is not known, so
        # none counts as synced before its next.
        assert CopyState.SYNCED not in {
            copy.state
            for row in await runtime.collections.reader.listed()
            if row.managed
            for copy in row.copies
        }
    finally:
        await runtime.stop()
