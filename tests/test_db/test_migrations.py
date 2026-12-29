"""Startup creates or upgrades the schema and safely accepts repeated runs."""

lazy import json
lazy import logging
lazy import sqlite3
lazy from collections.abc import Generator
lazy from contextlib import contextmanager
lazy from functools import cache
lazy from io import StringIO
lazy from pathlib import Path
lazy from typing import Any

lazy import pytest
lazy from alembic import command
lazy from alembic.config import Config
lazy from alembic.script import ScriptDirectory
lazy from sqlalchemy.engine import Connection
lazy from sqlalchemy.exc import IntegrityError
lazy from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
lazy from sqlalchemy.types import BOOLEAN, DATETIME, INTEGER, VARCHAR, TypeEngine
lazy from sqlmodel import (
    CheckConstraint,
    MetaData,
    String,
    Table,
    create_engine,
    insert,
    inspect,
    text,
)

lazy from overture.catalog_contract.contract import Entry
lazy from overture.collection_rules.formats import (
    SORT_TITLE_FORMAT_LENGTH,
    SUMMARY_FORMAT_LENGTH,
)
lazy from overture.db import metadata
lazy from overture.db import session as session_module
lazy from overture.db.models.media_collection import CollectionCopy, CollectionLibrary
lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.session import Database, alembic_config, run_migrations
lazy from overture.domain import MediaType
lazy from overture.runtime_paths import database_path, database_url
lazy from overture.schemas.jobs import JobEvent
lazy from overture.schemas.sync import SyncScheduleConfig
lazy from overture.services.collections.state import criteria_digest
lazy from tests.helpers.schema import head_revision

#: What a required column of a type holds in a row that says nothing about it.
_NEUTRAL: dict[type[TypeEngine[Any]], object] = {
    BOOLEAN: 0,
    DATETIME: "2026-01-01 00:00:00.000000",
    INTEGER: 0,
    VARCHAR: "",
}

#: What required columns that admit no neutral value hold instead: the values of
#: an ordinary movie, or of a regular Plex collection.
_ORDINARY: dict[str, object] = {
    **dict.fromkeys(
        (
            "actors",
            "companies",
            "countries",
            "directors",
            "genres",
            "labels",
            "networks",
            "origin_countries",
            "producers",
            "streaming",
            "tmdb_keywords",
            "writers",
        ),
        "[]",
    ),
    **dict.fromkeys(("entry", "payload_json", "state_json", "summary"), "{}"),
    "enabled": 1,
    "kind": "regular",
    "media_type": "movie",
    "monitored": 1,
    "order_type": "release.asc",
    "server_type": "plex",
}


@cache
def _revision_snapshots() -> dict[str, bytes]:
    """Walk the Alembic chain once and snapshot the in-memory DB at each revision."""
    config = alembic_config()
    script = ScriptDirectory.from_config(config)
    revisions = [rev.revision for rev in reversed(list(script.walk_revisions()))]
    raw = sqlite3.connect(":memory:")
    engine = create_engine("sqlite://", creator=lambda: raw)
    snapshots: dict[str, bytes] = {}
    try:
        for rev in revisions:
            with engine.begin() as conn:
                config.attributes["connection"] = conn
                command.upgrade(config, rev)
            snapshots[rev] = raw.serialize()
        snapshots["head"] = snapshots[revisions[-1]]
    finally:
        engine.dispose()
    return snapshots


@contextmanager
def _at_revision(revision: str) -> Generator[tuple[Connection, Config]]:
    """Open an isolated in-memory database already migrated to *revision*."""
    snapshot = _revision_snapshots()[revision]

    def connect() -> sqlite3.Connection:
        conn = sqlite3.connect(":memory:")
        conn.deserialize(snapshot)
        return conn

    engine = create_engine("sqlite://", creator=connect)
    try:
        with engine.begin() as conn:
            config = alembic_config()
            config.attributes["connection"] = conn
            yield conn, config
    finally:
        engine.dispose()


def _insert(conn: Connection, table: str, **values: object) -> None:
    """Insert a row, filling each required column left out as an ordinary one."""
    for column in inspect(conn).get_columns(table):
        name = column["name"]
        kind = type(column["type"])
        optional = column["nullable"] or column["default"] is not None
        # SQLite numbers a row without an id itself.
        if name in values or optional or (name == "id" and kind is INTEGER):
            continue
        values[name] = _ORDINARY.get(name, _NEUTRAL.get(kind))
    marks = ", ".join("?" * len(values))
    conn.exec_driver_sql(
        f"INSERT INTO {table} ({', '.join(values)}) VALUES ({marks})",  # ruff: ignore[suspicious-sql-string-construction] -- the names are the test's own
        tuple(values.values()),
    )


def _sync_table_names(connection: Connection) -> list[str]:
    return inspect(connection).get_table_names()


async def _table_names(engine: AsyncEngine) -> set[str]:
    async with engine.connect() as conn:
        return set(await conn.run_sync(_sync_table_names))


async def _revision(engine: AsyncEngine) -> str | None:
    async with engine.connect() as conn:
        rows = await conn.execute(text("select version_num from alembic_version"))
        row = rows.fetchone()
        return row[0] if row else None


async def test_a_fresh_database_is_created_at_head(tmp_path: Path) -> None:
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'fresh.db'}")
    try:
        async with engine.begin() as conn:
            await conn.run_sync(run_migrations)

        tables = await _table_names(engine)
        assert "media_items" in tables
        assert "alembic_version" in tables
        assert await _revision(engine) == head_revision()
    finally:
        await engine.dispose()


async def test_running_twice_is_a_no_op(tmp_path: Path) -> None:
    """Every restart runs this, so it has to be safe to repeat."""
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'twice.db'}")
    try:
        for _ in range(2):
            async with engine.begin() as conn:
                await conn.run_sync(run_migrations)
        assert await _revision(engine) == head_revision()
    finally:
        await engine.dispose()


async def test_only_an_existing_schema_upgrade_runs_the_pre_upgrade_hook(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[str] = []
    database = Database(database_url(tmp_path))

    async def record(revision: str) -> None:
        seen.append(revision)

    try:
        # A fresh database has no schema to upgrade, so the hook is not called.
        await database.initialize(record)
        assert seen == []

        def fake_pending(_connection: Connection) -> str:
            return "abc123"

        monkeypatch.setattr(session_module, "pending_upgrade", fake_pending)
        await database.initialize(record)
        assert seen == ["abc123"]
    finally:
        await database.close()


@pytest.mark.parametrize("invalid_reference", [False, True])
async def test_failed_startup_migration_rolls_back_and_restores_foreign_keys(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, invalid_reference: bool
) -> None:
    database = Database(f"sqlite+aiosqlite:///{tmp_path / 'rollback.db'}")
    try:
        await database.initialize()

        def failing_migration(connection: Connection) -> tuple[str, str]:
            connection.execute(
                insert(MediaItem).values(
                    **MediaItem(
                        id=1, media_type=MediaType.SHOW, title="Must roll back"
                    ).model_dump()
                )
            )
            if invalid_reference:
                connection.exec_driver_sql(
                    "INSERT INTO seasons (media_item_id, season_num, episode_count) "
                    "VALUES (999, 1, 1)"
                )
                return "head", "head"
            connection.exec_driver_sql("CREATE TABLE migration_probe (id INTEGER)")
            msg = "Migration failed"
            raise RuntimeError(msg)

        with monkeypatch.context() as patch:
            patch.setattr(session_module, "run_migrations", failing_migration)
            with pytest.raises(
                RuntimeError,
                match="invalid foreign-key references"
                if invalid_reference
                else "Migration failed",
            ):
                await database.initialize()

        async with database.engine.connect() as conn:
            assert (await conn.exec_driver_sql("PRAGMA foreign_keys")).scalar() == 1
            assert (await conn.exec_driver_sql("SELECT * FROM media_items")).all() == []
            assert (await conn.exec_driver_sql("SELECT * FROM seasons")).all() == []
        assert "migration_probe" not in await _table_names(database.engine)
        assert await _revision(database.engine) == head_revision()
        await database.initialize()
    finally:
        await database.close()


async def test_embedded_migrations_do_not_reconfigure_application_logging(
    tmp_path: Path,
) -> None:
    """Alembic must not disable the app's loggers during startup."""
    root = logging.getLogger()
    application_logger = logging.getLogger("overture.logging_probe")
    original_root_level = root.level
    original_handlers = list(root.handlers)
    original_disabled = application_logger.disabled
    root.setLevel(logging.INFO)
    application_logger.disabled = False
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'logging.db'}")
    try:
        async with engine.begin() as conn:
            await conn.run_sync(run_migrations)

        assert root.level == logging.INFO
        assert root.handlers == original_handlers
        assert application_logger.disabled is False
    finally:
        await engine.dispose()
        root.setLevel(original_root_level)
        root.handlers[:] = original_handlers
        application_logger.disabled = original_disabled


def test_autogenerate_finds_no_unapplied_changes() -> None:
    """``alembic check`` finds nothing to do: a model change needs a migration.

    It runs ``env.py``, so it compares with the same options as autogenerate.
    """
    with _at_revision("head") as (_conn, config):
        # Alembic otherwise writes to the stream it was first imported with,
        # which a second test session in one process has closed.
        config.stdout = StringIO()
        command.check(config)


def test_every_model_check_constraint_exists_at_head() -> None:
    """Autogenerate compares CHECK constraints by name only, so compare their rules."""
    with _at_revision("head") as (conn, _config):
        inspector = inspect(conn)
        migrated = {
            (table, check["name"], check["sqltext"])
            for table in inspector.get_table_names()
            for check in inspector.get_check_constraints(table)
        }

    declared = {
        (table.name, constraint.name, str(constraint.sqltext))
        for table in metadata.tables.values()
        for constraint in table.constraints
        if isinstance(constraint, CheckConstraint)
    }
    assert declared == migrated


def test_stored_minutes_become_seconds() -> None:
    with _at_revision("d55c703635bb") as (conn, config):
        _insert(conn, "media_items", id=1, title="Movie", duration_minutes=117)

        command.upgrade(config, "7fc9ce3c2813")
        assert conn.exec_driver_sql(
            "SELECT duration_seconds, sort_title FROM media_items"
        ).all() == [(7020, None)]


def test_saved_presets_are_dropped() -> None:
    with _at_revision("7fc9ce3c2813") as (conn, config):
        _insert(conn, "collection_presets", label="Mine")

        command.upgrade(config, "b3a91c4e5f27")
        assert "collection_presets" not in inspect(conn).get_table_names()


def test_a_movies_director_becomes_the_first_of_its_directors() -> None:
    with _at_revision("b3a91c4e5f27") as (conn, config):
        for item_id, director in ((1, "Ridley Scott"), (2, None)):
            _insert(
                conn,
                "media_items",
                id=item_id,
                title="Movie",
                director=director,
                director_etag="v1",
            )
        _insert(conn, "media_collections", id=1, title="Saga")

        command.upgrade(config, "c6d2e8f41a90")
        # A stored director loses its Etag, so the next sync reads them all.
        assert conn.exec_driver_sql(
            "SELECT directors, director_etag FROM media_items ORDER BY id"
        ).all() == [('["Ridley Scott"]', None), ("[]", "v1")]
        assert conn.exec_driver_sql(
            "SELECT deselected FROM media_collections"
        ).all() == [(0,)]


def _seed_collection(
    conn: Connection,
    collection_id: int,
    *,
    media_type: str,
    library_id: str,
    server_id: str,
    group: str,
    value: str | None = None,
) -> None:
    conn.execute(
        text(
            "INSERT INTO media_collections (id, server_item_id, media_type, "
            "library_id, server_type, kind, title, order_type, visible_home, "
            "visible_shared, "
            "visible_library, child_count, monitored, unsynced, deselected, "
            "collection_group, generated_value) VALUES (:id, :server, :type, :library, "
            "'plex', 'regular', 'Saga', 'release.asc', 0, 0, 0, 1, 1, 0, 0, :group, "
            ":value)"
        ),
        {
            "id": collection_id,
            "server": server_id,
            "type": media_type,
            "library": library_id,
            "group": group,
            "value": value,
        },
    )
    _insert(
        conn,
        "collection_rules",
        collection_id=collection_id,
        criteria_json=f'{{"library": "{library_id}"}}',
        smart=0,
    )


def _seed_group(
    conn: Connection, media_type: str, name: str, minimum: int | None
) -> None:
    conn.execute(
        text(
            "INSERT INTO collection_groups (server_type, media_type, name, "
            "minimum_items) VALUES ('plex', :type, :name, :minimum)"
        ),
        {"type": media_type, "name": name, "minimum": minimum},
    )


def test_collections_move_to_their_libraries_and_groups_are_shared() -> None:
    with _at_revision("c6d2e8f41a90") as (conn, config):
        _seed_collection(
            conn, 1, media_type="movie", library_id="m", server_id="a", group="Same"
        )
        _seed_collection(
            conn, 2, media_type="show", library_id="s", server_id="b", group="Same"
        )
        _seed_collection(
            conn,
            3,
            media_type="movie",
            library_id="m",
            server_id="c",
            group="Differ",
        )
        _seed_collection(
            conn,
            4,
            media_type="show",
            library_id="s",
            server_id="d",
            group="Differ",
        )
        _seed_collection(
            conn,
            5,
            media_type="movie",
            library_id="m",
            server_id="e",
            group="Set",
            value="1990",
        )
        _seed_collection(
            conn,
            6,
            media_type="movie",
            library_id="m2",
            server_id="f",
            group="Set",
            value="1990",
        )
        conn.execute(
            text(
                "INSERT INTO art_slots (collection_id, art_type, url) "
                "VALUES (6, 'poster', 'https://example.test/poster.jpg')"
            )
        )
        _seed_group(conn, "movie", "Same", None)
        _seed_group(conn, "show", "Same", 3)
        _seed_group(conn, "movie", "Differ", 1)
        _seed_group(conn, "show", "Differ", 2)
        # The name the shows' half would take is a group's already.
        _seed_group(conn, "movie", "Clash", 1)
        _seed_group(conn, "show", "Clash", 2)
        _seed_group(conn, "movie", "Clash (Shows)", None)
        _seed_group(conn, "movie", "Alike", 4)
        _seed_group(conn, "show", "Alike", 4)
        _insert(
            conn,
            "saved_schedules",
            kind="sync",
            name="Nightly",
            cron_expression="0 3 * * *",
            payload_json='{"collection_groups": ["Differ"]}',
        )
        conn.exec_driver_sql(
            "INSERT INTO saved_schedules (kind, name, enabled, cron_expression, "
            "payload_json, state_json, created_at, updated_at) VALUES ('sync', "
            "'Titles', 1, '0 3 * * *', '{}', '{}', '2026-01-01', '2026-01-01')"
        )

        command.upgrade(config, "e1f4a7c92b3d")

        assert conn.exec_driver_sql(
            "SELECT collection_id, library_id, media_type, server_item_id, "
            "criteria_json FROM collection_libraries ORDER BY id"
        ).all() == [
            (1, "m", "movie", "a", '{"library": "m"}'),
            (2, "s", "show", "b", '{"library": "s"}'),
            (3, "m", "movie", "c", '{"library": "m"}'),
            (4, "s", "show", "d", '{"library": "s"}'),
            (5, "m", "movie", "e", '{"library": "m"}'),
            (5, "m2", "movie", "f", '{"library": "m2"}'),
        ]
        # Groups that agree merge; ones that differ keep every setting.
        assert conn.exec_driver_sql(
            "SELECT name, minimum_items FROM collection_groups ORDER BY name"
        ).all() == [
            ("Alike", 4),
            ("Clash", 1),
            ("Clash (Shows)", None),
            ("Clash (Shows)+", 2),
            ("Differ", 1),
            ("Differ (Shows)", 2),
            ("Same", 3),
        ]
        assert conn.exec_driver_sql(
            "SELECT id, collection_group FROM media_collections ORDER BY id"
        ).all() == [
            (1, "Same"),
            (2, "Same"),
            (3, "Differ"),
            (4, "Differ (Shows)"),
            (5, "Set"),
        ]
        assert (
            conn.exec_driver_sql(
                "SELECT payload_json FROM saved_schedules WHERE name = 'Nightly'"
            ).scalar_one()
            == '{"collection_groups": ["Differ", "Differ (Shows)"]}'
        )
        assert (
            conn.exec_driver_sql(
                "SELECT child_count FROM media_collections WHERE id = 5"
            ).scalar_one()
            == 2
        )
        # Migrations run without cascades, so nothing of a merged row is left.
        assert conn.exec_driver_sql("SELECT count(*) FROM art_slots").scalar_one() == 0
        assert (
            conn.exec_driver_sql(
                "SELECT count(*) FROM collection_rules WHERE collection_id = 6"
            ).scalar_one()
            == 0
        )


def test_slots_select_uploads() -> None:
    with _at_revision("e1f4a7c92b3d") as (conn, config):
        _insert(conn, "media_items", id=1, title="Movie")
        conn.exec_driver_sql(
            "INSERT INTO art_slots (id, media_item_id, art_type, url) "
            "VALUES (1, 1, 'poster', 'https://images.test/p.jpg')"
        )

        command.upgrade(config, "f3b8d2a61c47")
        assert conn.exec_driver_sql("SELECT url, upload_hash FROM art_slots").all() == [
            ("https://images.test/p.jpg", None)
        ]
        conn.exec_driver_sql(
            "INSERT INTO art_slots (id, media_item_id, art_type, upload_hash) "
            "VALUES (2, 1, 'background', 'a')"
        )
        with pytest.raises(IntegrityError):
            conn.exec_driver_sql("UPDATE art_slots SET upload_hash = 'b' WHERE id = 1")


def test_movies_and_shows_keep_only_their_own_fields() -> None:
    with _at_revision("f3b8d2a61c47") as (conn, config):
        for item_id, media_type in ((1, "movie"), (2, "show")):
            conn.exec_driver_sql(
                "INSERT INTO media_items (id, media_type, title, monitored, "
                "genres, actors, writers, producers, countries, labels, "
                "origin_countries, tmdb_keywords, companies, networks, streaming, "
                "theme_provenance_cleared, directors, show_status, last_aired, "
                "edition, versions, tmdb_collection_id) VALUES "
                "(?, ?, 'Title', 1, '[]', '[]', '[]', '[]', "
                "'[]', '[]', '[]', '[]', '[]', '[\"HBO\"]', '[]', 0, '[]', "
                "'Released', '2020-01-01', 'Cut', 2, 10)",
                (item_id, media_type),
            )

        command.upgrade(config, "a4d7c1e93f20")
        assert conn.exec_driver_sql(
            "SELECT show_status, last_aired, networks, edition, versions, "
            "tmdb_collection_id FROM media_items ORDER BY id"
        ).all() == [
            (None, None, "[]", "Cut", 2, 10),
            ("Released", "2020-01-01", '["HBO"]', None, None, None),
        ]
        with pytest.raises(IntegrityError):
            conn.exec_driver_sql("UPDATE media_items SET edition = 'Cut' WHERE id = 2")


def test_stored_server_links_are_dropped() -> None:
    with _at_revision("a4d7c1e93f20") as (conn, config):
        _insert(
            conn,
            "media_collections",
            id=1,
            title="Saga",
            server_link="https://server/1",
        )

        command.upgrade(config, "b8e3f5a0c612")
        columns = {
            table: {column["name"] for column in inspect(conn).get_columns(table)}
            for table in ("media_items", "media_collections")
        }
        assert all("server_link" not in names for names in columns.values())


def test_collections_reference_group_rows() -> None:
    with _at_revision("b8e3f5a0c612") as (conn, config):
        _insert(conn, "collection_groups", id=7, name="Sagas", minimum_items=3)
        for collection_id, group in (
            (1, "Sagas"),
            (2, "Studios"),
            (3, None),
            (4, "Leftover"),
        ):
            _insert(
                conn,
                "media_collections",
                id=collection_id,
                title=f"C{collection_id}",
                collection_group=group,
            )
        # Collections 1-3 are managed; 4 is not, so it belongs to no group.
        for collection_id in (1, 2, 3):
            _insert(conn, "collection_rules", collection_id=collection_id)

        command.upgrade(config, "c2f9a7d4e815")
        assert conn.exec_driver_sql(
            "SELECT c.id, g.name, g.minimum_items FROM media_collections AS c "
            "LEFT JOIN collection_groups AS g ON g.id = c.group_id ORDER BY c.id"
        ).all() == [
            (1, "Sagas", 3),
            (2, "Studios", None),
            (3, "Ungrouped", None),
            (4, None, None),
        ]
        # A group its collections still reference cannot go.
        conn.exec_driver_sql("DELETE FROM collection_groups WHERE id = 7")
        assert conn.exec_driver_sql("PRAGMA foreign_key_check(media_collections)").all()


def test_items_and_collections_reference_a_library_row_for_each_key() -> None:
    with _at_revision("c2f9a7d4e815") as (conn, config):
        _insert(conn, "media_items", id=1, title="Movie", library_id="films")
        _insert(conn, "media_collections", id=1, title="Saga")
        conn.exec_driver_sql(
            "INSERT INTO collection_libraries (collection_id, library_id, "
            "media_type) VALUES (1, 'series', 'show')"
        )

        command.upgrade(config, "d6a1b3c8f957")
        # Titled by key until the next sync names them.
        assert conn.exec_driver_sql(
            "SELECT id, media_type, title, removed_at FROM libraries ORDER BY id"
        ).all() == [
            ("films", "movie", "films", None),
            ("series", "show", "series", None),
        ]
        assert not conn.exec_driver_sql("PRAGMA foreign_key_check").all()


def test_list_columns_become_shared_terms_in_order() -> None:
    with _at_revision("d6a1b3c8f957") as (conn, config):
        for item_id, media_type, genres, directors in (
            (1, "movie", '["Drama", "Action", "Drama", ""]', '["Lead"]'),
            (2, "show", '["Action"]', '["Ignored"]'),
        ):
            _insert(
                conn,
                "media_items",
                id=item_id,
                media_type=media_type,
                title="Title",
                genres=genres,
                directors=directors,
            )

        command.upgrade(config, "e5b2d8f1a346")
        assert conn.exec_driver_sql(
            "SELECT l.media_item_id, t.kind, t.name, l.position "
            "FROM media_item_terms AS l JOIN terms AS t ON t.id = l.term_id "
            "ORDER BY l.media_item_id, t.kind, l.position"
        ).all() == [
            (1, "director", "Lead", 0),
            (1, "genre", "Drama", 0),
            (1, "genre", "Action", 1),
            (2, "genre", "Action", 0),
        ]
        assert conn.exec_driver_sql("SELECT COUNT(*) FROM terms").all() == [(3,)]


def test_term_links_state_their_kind_and_are_clustered() -> None:
    with _at_revision("a8d3e6f0c271") as (conn, config):
        _insert(conn, "media_items", id=1, title="Title")
        _insert(conn, "terms", id=1, kind="genre", name="Drama")
        _insert(conn, "terms", id=2, kind="genre", name="Action")
        _insert(conn, "terms", id=3, kind="actor", name="Lead")
        _insert(conn, "media_item_terms", media_item_id=1, term_id=2, position=1)
        _insert(conn, "media_item_terms", media_item_id=1, term_id=1)
        _insert(conn, "media_item_terms", media_item_id=1, term_id=3)

        command.upgrade(config, "c9e4f1b7a2d3")
        assert conn.exec_driver_sql(
            "SELECT media_item_id, kind, position, term_id FROM media_item_terms "
            "ORDER BY media_item_id, kind, position"
        ).all() == [(1, "actor", 0, 3), (1, "genre", 0, 1), (1, "genre", 1, 2)]
        assert conn.exec_driver_sql("PRAGMA index_list(media_item_terms)").all()
        assert not conn.exec_driver_sql(
            "SELECT 1 FROM sqlite_schema WHERE name = 'media_item_terms' "
            "AND sql NOT LIKE '%WITHOUT ROWID%'"
        ).all()


def test_json_columns_are_renamed_typed_and_hold_only_valid_json() -> None:
    with _at_revision("e5b2d8f1a346") as (conn, config):
        conn.exec_driver_sql(
            "INSERT INTO collection_groups (id, server_type, name, generator_json) "
            "VALUES (1, 'plex', 'Decades', '{\"dimension\": \"decade\"}')"
        )
        conn.exec_driver_sql(
            "INSERT INTO task_schedule (task_name, enabled, cron_expression, "
            "payload_json) VALUES ('backup', 1, '0 3 * * *', '{\"a\": 1}')"
        )

        command.upgrade(config, "f7c4a9e2b158")
        assert conn.exec_driver_sql(
            "SELECT generator FROM collection_groups"
        ).all() == [('{"dimension": "decade"}',)]
        assert conn.exec_driver_sql("SELECT payload FROM task_schedule").all() == [
            ('{"a": 1}',)
        ]
        with pytest.raises(IntegrityError):
            conn.exec_driver_sql("UPDATE task_schedule SET payload = 'not json'")


def test_drawn_art_and_separators_are_added() -> None:
    with _at_revision("f7c4a9e2b158") as (conn, config):
        command.upgrade(config, "a8d3e6f0c271")
        _insert(conn, "collection_groups", id=1, name="Sagas", separator=1)
        _insert(
            conn, "media_collections", id=1, kind="separator", title="Sagas", group_id=1
        )
        with pytest.raises(IntegrityError):
            conn.exec_driver_sql(
                "INSERT INTO art_slots (collection_id, art_type, url, "
                "generated_style) VALUES (1, 'poster', 'https://x.test/p.jpg', "
                "'dark')"
            )


#: An application settings row as the revision before automatic art stores it.
_SETTINGS_BEFORE_AUTO_ART = {
    "id": 1,
    "collection_sync_mode": "sync",
    "collection_mode_default": "default",
    "collection_order_default": "release.asc",
    "collection_filtering_default": "user",
    "collection_visible_home": 0,
    "collection_visible_shared": 0,
    "collection_visible_library": 0,
    "collection_minimum_items": 2,
    "collection_delete_below_minimum": 1,
    "collection_auto_match_art": 1,
    "collection_auto_generate_art": 0,
    "collection_auto_match_theme": 0,
    "collection_sort_title_format": "",
    "collection_summary_format": "",
    "collection_delete_when_inactive": 1,
    "collection_sync_schedule": "0 3 * * *",
    "collection_sync_enabled": 1,
    "collection_request_missing": 0,
    "collection_import_unmanaged": 1,
    "overturedb_no_theme": 1,
    "overturedb_browse": 1,
    "tmdb_region": "US",
    "radarr_root_folder": "",
    "radarr_search": 0,
    "sonarr_root_folder": "",
    "sonarr_search": 0,
    "auto_match_art": 0,
    "workflow": "art_and_themes",
    "theme_search_format": "{title}",
    "min_duration_seconds": 20,
    "max_duration_seconds": 600,
    "normalize_theme_loudness": 1,
    "skip_media_server_tmdb_urls": 0,
    "disable_media_server_art": 0,
    "aspect_ratio_tolerance": "strict",
    "tmdb_language_filter": "en_null",
    "auto_advance": "slots_and_items",
    "auto_advance_skip_completed": 1,
    "auto_unmonitor": "art_and_theme",
}


def _seed_settings(conn: Connection) -> None:
    """Store the settings row as it was before ``auto_art`` replaced the switches."""
    settings = Table("app_settings", MetaData(), autoload_with=conn)
    conn.execute(insert(settings).values(_SETTINGS_BEFORE_AUTO_ART))


def test_automatic_art_combines_each_tiers_switches_and_schedules_move_to_sync() -> (
    None
):
    with _at_revision("c9e4f1b7a2d3") as (conn, config):
        _seed_settings(conn)
        conn.exec_driver_sql(
            "INSERT INTO collection_groups (id, server_type, name, separator, "
            "auto_generate_art, sync_schedule) VALUES "
            "(1, 'plex', 'Sagas', 0, 1, '0 4 * * *'), "
            "(2, 'plex', 'Studios', 0, NULL, NULL), "
            "(3, 'plex', 'Off', 0, NULL, NULL)"
        )
        conn.exec_driver_sql(
            "UPDATE collection_groups SET sync_enabled = 0 WHERE id = 3"
        )
        _insert(conn, "media_collections", id=1, title="Saga", group_id=1)
        _insert(conn, "collection_rules", collection_id=1, auto_match_art=0)

        command.upgrade(config, "b4d7e2a9c815")

        assert conn.exec_driver_sql(
            "SELECT collection_auto_art, collection_drawn_style, "
            "collection_backgrounds FROM app_settings"
        ).all() == [("match", "dark", 1)]
        assert conn.exec_driver_sql(
            "SELECT name, auto_art FROM collection_groups ORDER BY id"
        ).all() == [("Sagas", "match_or_draw"), ("Studios", None), ("Off", None)]
        # The collection turned matching off and inherited its group's drawing.
        assert conn.exec_driver_sql("SELECT auto_art FROM collection_rules").all() == [
            ("draw",)
        ]
        schedules = conn.exec_driver_sql(
            "SELECT name, cron_expression, payload FROM saved_schedules "
            "WHERE kind = 'sync' ORDER BY cron_expression"
        ).all()
        assert [(name, cron) for name, cron, _ in schedules] == [
            ("Collections (0 3 * * *)", "0 3 * * *"),
            ("Collections (0 4 * * *)", "0 4 * * *"),
        ]
        assert [
            json.loads(payload)["collection_groups"] for *_, payload in (schedules)
        ] == [["Studios", "Ungrouped"], ["Sagas"]]
        SyncScheduleConfig.model_validate(json.loads(schedules[0][2]))


def test_matching_becomes_overturedb_then_tmdb_and_rules_and_theme_search_appear() -> (
    None
):
    with _at_revision("c9e4f1b7a2d3") as (conn, config):
        _seed_settings(conn)
        command.upgrade(config, "b4d7e2a9c815")
        _insert(conn, "collection_groups", id=1, name="Sagas", auto_art="match_or_draw")
        _insert(conn, "collection_groups", id=2, name="Studios", auto_art="draw")
        conn.exec_driver_sql("UPDATE app_settings SET collection_auto_art = 'match'")

        command.upgrade(config, "e8a3c5d1f702")

        assert conn.exec_driver_sql(
            "SELECT collection_auto_art, auto_search_themes FROM app_settings"
        ).all() == [("overturedb_tmdb", 1)]
        assert conn.exec_driver_sql(
            "SELECT auto_art FROM collection_groups ORDER BY id"
        ).all() == [("overturedb_tmdb_draw",), ("draw",)]
        slot_columns = {
            column["name"] for column in inspect(conn).get_columns("art_slots")
        }
        assert "generated_title_only" in slot_columns
        assert "generated_textless" not in slot_columns
        conn.exec_driver_sql(
            "INSERT INTO notification_rules VALUES ('sync', 1, 0, 'changes', 0)"
        )
        with pytest.raises(IntegrityError):
            conn.exec_driver_sql(
                "INSERT INTO notification_rules VALUES ('backup', 1, 0, 'often', 0)"
            )


def test_collections_start_with_their_own_posters_and_keep_consistent_ones() -> None:
    with _at_revision("c9e4f1b7a2d3") as (conn, config):
        _seed_settings(conn)
        command.upgrade(config, "e8a3c5d1f702")
        _insert(
            conn, "public_dataset_collections", tmdb_id=10, title="Star Wars Collection"
        )

        command.upgrade(config, "8e103f5cf701")

        assert conn.exec_driver_sql(
            "SELECT collection_overturedb_posters FROM app_settings"
        ).all() == [("individual",)]
        for table in ("collection_groups", "collection_rules"):
            assert "overturedb_posters" in {
                column["name"] for column in inspect(conn).get_columns(table)
            }
        assert conn.exec_driver_sql(
            "SELECT consistent_poster_url FROM public_dataset_collections"
        ).all() == [(None,)]


def test_the_collections_of_the_server_synced_last_are_kept() -> None:
    with _at_revision("8e103f5cf701") as (conn, config):
        _insert(conn, "collection_groups", id=1, name="Sagas")
        _insert(conn, "collection_groups", id=2, server_type="jellyfin", name="Sagas")
        conn.exec_driver_sql(
            "INSERT INTO media_collections (id, server_type, kind, title, "
            "order_type, visible_home, visible_shared, visible_library, "
            "child_count, monitored, unsynced, deselected, group_id, "
            "last_synced_at) VALUES "
            "(1, 'plex', 'regular', 'Old', 'release.asc', 0, 0, 0, 0, 1, 0, 0, 1, "
            "'2026-01-01 00:00:00'), "
            "(2, 'jellyfin', 'regular', 'New', 'release.asc', 0, 0, 0, 0, 1, 0, "
            "0, 2, '2026-02-01 00:00:00')"
        )
        _insert(conn, "collection_rules", collection_id=1)

        command.upgrade(config, "b7e2c4f9a1d6")

        assert conn.exec_driver_sql(
            "SELECT id, title FROM media_collections"
        ).all() == [(2, "New")]
        assert conn.exec_driver_sql("SELECT id FROM collection_groups").all() == [(2,)]
        assert conn.exec_driver_sql("SELECT * FROM collection_rules").all() == []
        with pytest.raises(IntegrityError):
            _insert(conn, "collection_groups", name="Sagas")


def test_selections_take_the_hash_of_the_file_recorded_for_them() -> None:
    with _at_revision("b7e2c4f9a1d6") as (conn, config):
        conn.exec_driver_sql(
            "INSERT INTO media_items (id, media_type, title, monitored, "
            "theme_provenance_cleared, youtube_id, theme_file_hash) VALUES "
            "(1, 'movie', 'Chosen', 1, 0, 'abc', 't1'), "
            "(2, 'movie', 'Unchosen', 1, 0, NULL, 't2')"
        )
        conn.exec_driver_sql(
            "INSERT INTO art_slots (id, media_item_id, art_type, url, "
            "upload_hash, file_hash, generated_title_only) VALUES "
            "(1, 1, 'poster', 'https://images.test/p.jpg', NULL, 'p1', 0), "
            "(2, 1, 'background', NULL, NULL, 'b1', 0), "
            "(3, 2, 'poster', NULL, 'u', 'u', 0), "
            "(4, 2, 'background', 'https://images.test/b.jpg', NULL, NULL, 0)"
        )

        command.upgrade(config, "d2a7f5c3e9b1")

        assert conn.exec_driver_sql(
            "SELECT id, selection_hash FROM art_slots ORDER BY id"
        ).all() == [(1, "p1"), (2, None), (3, "u"), (4, None)]
        assert conn.exec_driver_sql(
            "SELECT id, theme_selection_hash FROM media_items ORDER BY id"
        ).all() == [(1, "t1"), (2, None)]


def test_catalog_rows_runs_rules_and_schedule_take_the_catalog_name() -> None:
    with _at_revision("d2a7f5c3e9b1") as (conn, config):
        _insert(conn, "public_dataset_items", id=1, media_type="show", tmdb_id=5)
        conn.exec_driver_sql(
            "INSERT INTO public_dataset_seasons (id, public_dataset_item_id, "
            "season_num, poster_url) VALUES (1, 1, 1, 'https://images.test/s.jpg')"
        )
        _insert(
            conn, "public_dataset_collections", tmdb_id=10, title="Star Wars Collection"
        )
        _insert(conn, "public_dataset_drafts", tmdb_id=7)
        conn.exec_driver_sql(
            "INSERT INTO job_runs (id, kind, started_at, event, summary, total, "
            "log_total, cleared) VALUES ('r1', 'public_dataset_sync', "
            "'2026-11-01 00:00:00', 'public-dataset.sync.completed', '{}', "
            "0, 0, 0), "
            "('r2', 'sync', '2026-11-01 00:00:00', 'sync.completed', '{}', 0, 0, 0)"
        )
        conn.exec_driver_sql(
            "INSERT INTO notification_rules VALUES "
            "('public_dataset_sync', 1, 0, 'always', 0)"
        )
        conn.exec_driver_sql(
            "INSERT INTO task_schedule (task_name, enabled, cron_expression, "
            "payload) VALUES ('public_dataset', 1, '0 0 * * *', '{}')"
        )

        command.upgrade(config, "c9e4b1a7d385")

        assert conn.exec_driver_sql(
            "SELECT s.season_num FROM catalog_item_seasons s "
            "JOIN catalog_items i ON i.id = s.catalog_item_id"
        ).all() == [(1,)]
        assert conn.exec_driver_sql("SELECT title FROM catalog_collections").all() == [
            ("Star Wars Collection",)
        ]
        assert conn.exec_driver_sql("SELECT tmdb_id FROM catalog_drafts").all() == [
            (7,)
        ]
        assert conn.exec_driver_sql(
            "SELECT id, kind, event FROM job_runs ORDER BY id"
        ).all() == [
            ("r1", "catalog_sync", "catalog.sync.completed"),
            ("r2", "sync", "sync.completed"),
        ]
        assert conn.exec_driver_sql("SELECT kind FROM notification_rules").all() == [
            ("catalog_sync",)
        ]
        assert conn.exec_driver_sql("SELECT task_name FROM task_schedule").all() == [
            ("catalog",)
        ]
        assert [
            (key["referred_table"], key["constrained_columns"], key.get("options"))
            for key in inspect(conn).get_foreign_keys("catalog_item_seasons")
        ] == [("catalog_items", ["catalog_item_id"], {"ondelete": "CASCADE"})]


def test_automatic_art_choices_and_colours_take_the_generated_name() -> None:
    with _at_revision("c9e4f1b7a2d3") as (conn, config):
        _seed_settings(conn)
        command.upgrade(config, "c9e4b1a7d385")
        conn.exec_driver_sql(
            "UPDATE app_settings SET collection_auto_art = 'overturedb_tmdb_draw', "
            "collection_drawn_style = 'light'"
        )
        conn.exec_driver_sql(
            "INSERT INTO collection_groups (id, name, separator, auto_art, "
            "drawn_style) VALUES (1, 'Sagas', 0, 'draw', 'accent'), "
            "(2, 'Studios', 0, 'tmdb', NULL)"
        )

        command.upgrade(config, "f2b6d9a4c731")

        assert conn.exec_driver_sql(
            "SELECT collection_auto_art, collection_generated_style FROM app_settings"
        ).all() == [("overturedb_tmdb_generate", "light")]
        assert conn.exec_driver_sql(
            "SELECT auto_art, generated_style FROM collection_groups ORDER BY id"
        ).all() == [("generate", "accent"), ("tmdb", None)]
        with pytest.raises(IntegrityError):
            conn.exec_driver_sql("UPDATE collection_groups SET auto_art = 'draw'")


_V3_COLLECTION_DRAFT = {
    "media_type": "collection",
    "title": "Saga",
    "tmdb_id": 10,
    "poster_url": "https://image.tmdb.org/t/p/original/p.jpg",
    "background_url": None,
    "youtube_id_overturedb": None,
    "youtube_id_themerrdb": None,
    "consistent_poster_url": "https://theposterdb.com/api/assets/2503",
}


def test_collection_poster_styles_split_into_individual_matte_and_overlay() -> None:
    with _at_revision("c9e4f1b7a2d3") as (conn, config):
        _seed_settings(conn)
        command.upgrade(config, "f2b6d9a4c731")
        conn.exec_driver_sql(
            "UPDATE app_settings SET collection_overturedb_posters = 'consistent'"
        )
        conn.exec_driver_sql(
            "INSERT INTO collection_groups (id, name, separator, "
            "overturedb_posters) VALUES (1, 'Sagas', 0, 'consistent')"
        )
        conn.exec_driver_sql(
            "INSERT INTO catalog_collections (tmdb_id, title, poster_url, "
            "consistent_poster_url, no_theme) VALUES (10, 'Saga', "
            "'https://image.tmdb.org/t/p/original/p.jpg', "
            "'https://theposterdb.com/api/assets/2503', 0)"
        )
        conn.exec_driver_sql(
            "INSERT INTO catalog_drafts (media_type, tmdb_id, entry, updated_at) "
            "VALUES ('collection', 10, "
            "'" + json.dumps(_V3_COLLECTION_DRAFT) + "', '2026-08-26T12:00:00Z')"
        )
        plain = {
            key: value
            for key, value in _V3_COLLECTION_DRAFT.items()
            if key != "consistent_poster_url"
        }
        conn.exec_driver_sql(
            "INSERT INTO catalog_drafts (media_type, tmdb_id, entry, updated_at) "
            "VALUES ('collection', 11, ?, '2026-08-26T12:00:00Z')",
            (json.dumps({**plain, "tmdb_id": 11}),),
        )

        command.upgrade(config, "a4e9c2b8f517")

        assert conn.exec_driver_sql(
            "SELECT collection_overturedb_posters FROM app_settings"
        ).all() == [("overlay",)]
        assert conn.exec_driver_sql(
            "SELECT overturedb_posters FROM collection_groups"
        ).all() == [("overlay",)]
        assert conn.exec_driver_sql(
            "SELECT poster_url_individual, poster_url_matte, poster_url_overlay "
            "FROM catalog_collections"
        ).all() == [
            (
                "https://image.tmdb.org/t/p/original/p.jpg",
                None,
                "https://theposterdb.com/api/assets/2503",
            )
        ]
        (draft_json,) = conn.exec_driver_sql(
            "SELECT entry FROM catalog_drafts WHERE tmdb_id = 10"
        ).one()
        assert json.loads(draft_json) == {
            "media_type": "collection",
            "title": "Saga",
            "tmdb_id": 10,
            "poster_url_individual": "https://image.tmdb.org/t/p/original/p.jpg",
            "poster_url_matte": None,
            "poster_url_overlay": "https://theposterdb.com/api/assets/2503",
            "background_url": None,
            "youtube_id_overturedb": None,
            "youtube_id_themerrdb": None,
        }


def test_collection_poster_links_take_the_style_overturedb_holds_them_as() -> None:
    with _at_revision("a4e9c2b8f517") as (conn, config):
        conn.exec_driver_sql(
            "INSERT INTO catalog_collections (tmdb_id, title, "
            "poster_url_individual, poster_url_matte, no_theme) VALUES "
            "(10, 'Saga', 'https://image.tmdb.org/t/p/original/i.jpg', "
            "'https://theposterdb.com/api/assets/2503', 0)"
        )
        _insert(conn, "media_collections", id=1, title="Saga", tmdb_collection_id=10)
        _insert(conn, "media_collections", id=2, title="Other")
        conn.exec_driver_sql(
            "INSERT INTO art_slots (id, collection_id, art_type, url, "
            "generated_title_only) VALUES "
            "(1, 1, 'poster', 'https://theposterdb.com/api/assets/2503', 0), "
            "(2, 2, 'poster', 'https://image.tmdb.org/t/p/original/o.jpg', 0), "
            "(3, 1, 'background', 'https://image.tmdb.org/t/p/original/b.jpg', 0)"
        )
        # A poster from a site OvertureDB takes no links of is its own choice.
        _insert(conn, "media_collections", id=3, title="Third", tmdb_collection_id=10)
        conn.exec_driver_sql(
            "INSERT INTO art_slots (id, collection_id, art_type, url, "
            "generated_title_only) VALUES "
            "(4, 3, 'poster', 'https://example.com/poster.jpg', 0)"
        )

        command.upgrade(config, "b6f1d3a8e524")

        assert conn.exec_driver_sql(
            "SELECT id, poster_style FROM art_slots ORDER BY id"
        ).all() == [(1, "matte"), (2, "individual"), (3, None), (4, "individual")]
        with pytest.raises(IntegrityError):
            conn.exec_driver_sql(
                "UPDATE art_slots SET poster_style = NULL WHERE id = 1"
            )


def test_saved_filters_are_kept_by_media_type_and_name() -> None:
    with _at_revision("b6f1d3a8e524") as (conn, config):
        assert "saved_filters" not in inspect(conn).get_table_names()

        command.upgrade(config, "c3e7a1f9b204")
        _insert(conn, "saved_filters", name="Horror", criteria="{}")
        with pytest.raises(IntegrityError):
            _insert(conn, "saved_filters", name="Horror", criteria="{}")


def test_one_servers_titles_become_copies_of_server_one() -> None:
    with _at_revision("c3e7a1f9b204") as (conn, config):
        for statement in (
            (
                "INSERT INTO task_schedule (task_name, enabled, cron_expression, "
                "payload) VALUES ('sync_server', 0, '', "
                '\'{"last_media_server": "abc"}\')'
            ),
            (
                "INSERT INTO libraries (id, media_type, title) "
                "VALUES ('7', 'movie', 'Movies')"
            ),
            (
                "INSERT INTO media_items (id, media_type, title, server_item_id, "
                "library_id, monitored, theme_provenance_cleared, director_etag) "
                "VALUES (5, 'movie', 'Film', '100', '7', 1, 0, 'v1')"
            ),
            "INSERT INTO terms (id, kind, name) VALUES (1, 'label', 'Fav')",
            "INSERT INTO media_item_terms VALUES (5, 'label', 0, 1)",
            (
                "INSERT INTO seasons (id, media_item_id, season_num, "
                "server_item_id, file_count) VALUES (9, 5, 1, 's1', 0)"
            ),
            (
                "INSERT INTO media_collections (id, title, kind, order_type, "
                "visible_home, visible_shared, visible_library, child_count, "
                "monitored, deselected, unsynced, server_path) VALUES (3, 'Saga', "
                "'regular', 'release.asc', 0, 0, 0, 0, 1, 0, 0, '/boxsets/Saga')"
            ),
            (
                "INSERT INTO collection_libraries (collection_id, library_id, "
                "media_type, server_item_id) VALUES (3, '7', 'movie', 'c1')"
            ),
            (
                "INSERT INTO saved_schedules (id, kind, name, cron_expression, "
                "enabled, payload, state, created_at, updated_at) VALUES (1, "
                "'sync', 'Poll', '* * * * *', 1, '{\"library_ids\": [\"7\"]}', "
                "'{\"checkpoint\": \"2026-01-01T00:00:00Z\"}', '2026-01-01', "
                "'2026-01-01')"
            ),
            (
                "INSERT INTO saved_schedules (id, kind, name, cron_expression, "
                "enabled, payload, state, created_at, updated_at) VALUES "
                "(2, 'sync', 'Plain', '* * * * *', 1, '{}', '{}', "
                "'2026-01-01', '2026-01-01'), "
                "(3, 'sync', 'Null', '* * * * *', 1, "
                "'{\"library_id\": \"7\"}', 'null', '2026-01-01', '2026-01-01')"
            ),
        ):
            conn.exec_driver_sql(statement)

        command.upgrade(config, "e4b1c8f2a903")
        # No server has a place in MEDIA_SERVERS until Overture starts.
        assert conn.exec_driver_sql(
            "SELECT id, key, server_type, identity, position, "
            "removed_at IS NOT NULL FROM media_servers"
        ).all() == [(1, None, None, "abc", None, 1)]
        assert conn.exec_driver_sql(
            "SELECT media_item_id, server_id, server_item_id, library_id, "
            "labels, director_etag FROM media_item_copies"
        ).all() == [(5, 1, "100", "1:7", '["Fav"]', "v1")]
        assert conn.exec_driver_sql("SELECT * FROM season_copies").all() == [
            (9, 1, "s1")
        ]
        assert conn.exec_driver_sql(
            "SELECT library_id, server_id, server_path FROM collection_libraries"
        ).all() == [("1:7", 1, "/boxsets/Saga")]
        assert conn.exec_driver_sql(
            "SELECT payload, state FROM saved_schedules"
        ).all() == [
            (
                '{"library_ids": ["1:7"]}',
                '{"checkpoints": {"1": "2026-01-01T00:00:00Z"}}',
            ),
            ("{}", "{}"),
            ('{"library_id": "1:7"}', "null"),
        ]
        assert not conn.exec_driver_sql(
            "SELECT 1 FROM task_schedule WHERE task_name = 'sync_server'"
        ).all()


def test_show_orders_are_admitted() -> None:
    with _at_revision("e4b1c8f2a903") as (conn, config):
        _insert(conn, "collection_groups", id=1, name="Airing")
        _insert(conn, "collection_groups", id=2, name="Backlog")
        with pytest.raises(IntegrityError):
            conn.exec_driver_sql(
                "UPDATE collection_groups SET order_type = 'episode_added.desc'"
            )

        command.upgrade(config, "3ae7fb38a1bb")
        conn.exec_driver_sql(
            "UPDATE collection_groups SET order_type = 'episode_added.desc' "
            "WHERE id = 1"
        )
        conn.exec_driver_sql(
            "UPDATE collection_groups SET order_type = 'unplayed_episodes.asc' "
            "WHERE id = 2"
        )


def test_automatic_art_and_overturedb_posters_become_ordered_lists() -> None:
    with _at_revision("c9e4f1b7a2d3") as (conn, config):
        _seed_settings(conn)
        command.upgrade(config, "3ae7fb38a1bb")
        conn.exec_driver_sql(
            "UPDATE app_settings SET collection_auto_art = "
            "'overturedb_tmdb_generate', collection_overturedb_posters = 'matte'"
        )
        conn.exec_driver_sql(
            "INSERT INTO collection_groups (id, name, separator, auto_art, "
            "overturedb_posters) VALUES (1, 'Sagas', 0, 'off', NULL), "
            "(2, 'Decades', 0, NULL, 'overlay')"
        )

        command.upgrade(config, "d5a2f8c3e916")

        assert conn.exec_driver_sql(
            "SELECT collection_auto_art, collection_overturedb_posters, "
            "collection_themes FROM app_settings"
        ).all() == [('["overturedb", "tmdb", "generate"]', '["matte"]', 1)]
        assert conn.exec_driver_sql(
            "SELECT auto_art, overturedb_posters, themes FROM collection_groups "
            "ORDER BY id"
        ).all() == [("[]", None, None), (None, '["overlay"]', None)]
        with pytest.raises(IntegrityError):
            conn.exec_driver_sql(
                "UPDATE collection_groups SET auto_art = 'off' WHERE id = 1"
            )


def test_saved_filters_become_one_per_name_for_movies_and_shows() -> None:
    ids = (
        '{"mode": "all", "conditions": [{"kind": "source", "operator": "is", '
        '"source": {"type": "tmdb_item", "tmdb_ids": [1]}}]}'
    )
    with _at_revision("d5a2f8c3e916") as (conn, config):
        for row_id, media_type, name, criteria in (
            (1, "movie", "Horror", '{"mode": "all"}'),
            (2, "show", "horror", '{"mode": "all"}'),
            (3, "movie", "New", '{"mode": "all"}'),
            (4, "show", "New", '{"mode": "any"}'),
            (5, "movie", "Picks", ids),
            (6, "show", "Picks", ids),
            (7, "movie", "Old", '{"mode": "all"}'),
            (8, "show", "Old", '{"mode": "any"}'),
            (9, "movie", "Old (shows)", '{"mode": "all"}'),
            (10, "movie", "Old (shows 2)", '{"mode": "all"}'),
        ):
            conn.exec_driver_sql(
                "INSERT INTO saved_filters (id, media_type, name, criteria, "
                "created_at, updated_at) VALUES (?, ?, ?, ?, '2026-11-16', "
                "'2026-11-16')",
                (row_id, media_type, name, criteria),
            )

        command.upgrade(config, "f1b8d4e6a273")

        # The same IDs name a movie and a show, so those stay apart.
        assert conn.exec_driver_sql(
            "SELECT id, name, media_type FROM saved_filters ORDER BY id"
        ).all() == [
            (1, "Horror", None),
            (3, "New", None),
            (4, "New (shows)", None),
            (5, "Picks", "movie"),
            (6, "Picks (shows)", "show"),
            (7, "Old", None),
            (8, "Old (shows 3)", None),
            (9, "Old (shows)", None),
            (10, "Old (shows 2)", None),
        ]
        with pytest.raises(IntegrityError):
            _insert(conn, "saved_filters", name="New", criteria="{}")


def test_job_log_lines_keep_their_lines_and_name_no_server() -> None:
    with _at_revision("f1b8d4e6a273") as (conn, config):
        conn.exec_driver_sql(
            "INSERT INTO job_runs (id, kind, started_at, event, summary, total, "
            "log_total, cleared) VALUES ('run', 'sync', '2026-11-18', "
            "'sync.completed', '{}', 0, 1, 0)"
        )
        conn.exec_driver_sql(
            "INSERT INTO job_log_lines (run_id, ordinal, outcome, entry) "
            "VALUES ('run', 0, 'Added', '{\"outcome\": \"Added\"}')"
        )

        command.upgrade(config, "a4c7e1d9b352")

        assert conn.exec_driver_sql(
            "SELECT ordinal, outcome, server FROM job_log_lines"
        ).all() == [(0, "Added", None)]


def test_fingerprints_of_an_earlier_format_are_cleared_and_current_ones_kept() -> None:
    with _at_revision("b9e2f4a7c613") as (conn, config):
        _insert(conn, "media_items", id=1, title="Alien")
        conn.exec_driver_sql(
            "INSERT INTO art_slots (id, media_item_id, art_type, file_hash, "
            "phash, generated_title_only) VALUES "
            "(1, 1, 'poster', 'p', ?, 0), (2, 1, 'background', 'b', ?, 0)",
            ("0" * 16, "a" * 64),
        )

        command.upgrade(config, "c4f8a2e6b913")

        assert conn.exec_driver_sql(
            "SELECT id, phash FROM art_slots ORDER BY id"
        ).all() == [(1, None), (2, "a" * 64)]


def _collection_condition(value: str, operator: str = "is") -> dict[str, object]:
    return {
        "kind": "field",
        "field": "collection",
        "operator": operator,
        "value": value,
    }


def test_collection_conditions_name_collections_by_id() -> None:
    with _at_revision("c4f8a2e6b913") as (conn, config):
        conn.exec_driver_sql(
            "INSERT INTO media_servers (id, key, title, server_type, identity, "
            "position) VALUES (1, 'plex', 'Plex', 'plex', 'plex:a', 0)"
        )
        _insert(conn, "libraries", id="1:1", server_id=1, title="Movies")
        _insert(conn, "libraries", id="1:2", server_id=1, title="Films")
        for collection_id, title in ((3, "Top"), (4, "Saga"), (5, "Saga")):
            _insert(
                conn,
                "media_collections",
                id=collection_id,
                title=title,
                last_synced_at="2026-11-18",
            )
        criteria = {
            "mode": "all",
            "conditions": [
                _collection_condition("top"),
                _collection_condition("Saga", "is_not"),
                _collection_condition("Gone"),
                {"kind": "field", "field": "year", "operator": "is", "value": 1977},
            ],
            "groups": [],
        }
        # A JSON column holds no criteria or generator as JSON's null.
        _insert(conn, "collection_groups", id=1, name="Plain", generator="null")
        for part_id, collection_id, library_id, stored in (
            (1, 3, "1:1", json.dumps(criteria)),
            (2, 4, "1:1", None),
            (3, 5, "1:2", "null"),
        ):
            conn.exec_driver_sql(
                "INSERT INTO collection_libraries (id, collection_id, "
                "library_id, media_type, server_id, criteria) VALUES "
                "(?, ?, ?, 'movie', 1, ?)",
                (part_id, collection_id, library_id, stored),
            )
        conn.exec_driver_sql(
            "INSERT INTO saved_filters (id, name, criteria, created_at, "
            "updated_at) VALUES (1, 'Sagas', ?, '2026-11-18', '2026-11-18')",
            (json.dumps({"conditions": [_collection_condition("saga")]}),),
        )

        command.upgrade(config, "d7b3e9a1c524")

        [part] = conn.exec_driver_sql(
            "SELECT criteria FROM collection_libraries WHERE id = 1"
        ).one()
        # Only collection 4 named Saga is in the library.
        assert json.loads(part) == {
            "mode": "all",
            "conditions": [
                _collection_condition("3"),
                _collection_condition("4", "is_not"),
                _collection_condition("0"),
                {"kind": "field", "field": "year", "operator": "is", "value": 1977},
            ],
            "groups": [],
        }
        assert conn.exec_driver_sql(
            "SELECT generator FROM collection_groups"
        ).all() == [("null",)]
        assert conn.exec_driver_sql(
            "SELECT criteria FROM collection_libraries WHERE id = 3"
        ).all() == [("null",)]
        [saved] = conn.exec_driver_sql("SELECT criteria FROM saved_filters").one()
        assert json.loads(saved) == {
            "conditions": [],
            "groups": [
                {
                    "mode": "any",
                    "conditions": [
                        _collection_condition("4"),
                        _collection_condition("5"),
                    ],
                    "groups": [],
                }
            ],
        }


def test_job_log_lines_name_their_server_by_number() -> None:
    with _at_revision("d7b3e9a1c524") as (conn, config):
        conn.exec_driver_sql(
            "INSERT INTO media_servers (id, key, title, server_type, identity, "
            "position) VALUES (2, 'plex', 'Plex', 'plex', 'plex:a', 0)"
        )
        conn.exec_driver_sql(
            "INSERT INTO job_runs (id, kind, started_at, event, summary, total, "
            "log_total, cleared) VALUES ('run', 'sync', '2026-11-18', "
            "'sync.completed', '{}', 0, 2, 0)"
        )
        for ordinal, server in ((0, "Plex"), (1, None)):
            _insert(
                conn,
                "job_log_lines",
                run_id="run",
                ordinal=ordinal,
                outcome="Added",
                server=server,
                entry=json.dumps({"outcome": "Added", "server": server}),
            )

        command.upgrade(config, "e2a6c8f4d137")

        rows = conn.exec_driver_sql(
            "SELECT ordinal, server_id, entry FROM job_log_lines ORDER BY ordinal"
        ).all()
        assert [(row[0], row[1], json.loads(row[2])) for row in rows] == [
            (0, 2, {"outcome": "Added", "server": "Plex", "server_id": 2}),
            (1, None, {"outcome": "Added", "server": None}),
        ]


def test_generated_posters_show_the_group_until_a_tier_hides_it() -> None:
    with _at_revision("e2a6c8f4d137") as (conn, config):
        _insert(conn, "collection_groups", id=1, name="Sagas")
        command.upgrade(config, "f5d1b7e3a982")

        assert conn.exec_driver_sql(
            "SELECT generated_title_only FROM collection_groups"
        ).all() == [(None,)]
        assert "collection_generated_title_only" in {
            column["name"] for column in inspect(conn).get_columns("app_settings")
        }


def test_empty_json_values_become_sql_null_and_json_null_is_refused() -> None:
    with _at_revision("f5d1b7e3a982") as (conn, config):
        conn.exec_driver_sql(
            "INSERT INTO collection_groups (id, name, separator, generator, "
            "auto_art) VALUES (1, 'Plain', 0, 'null', '[\"generate\"]')"
        )

        command.upgrade(config, "a1f6c3e8d590")

        assert conn.exec_driver_sql(
            "SELECT generator, auto_art FROM collection_groups"
        ).all() == [(None, '["generate"]')]
        with pytest.raises(IntegrityError, match="ck_collection_groups_generator"):
            conn.exec_driver_sql("UPDATE collection_groups SET generator = 'null'")


def test_stored_runs_count_targets_from_their_counters() -> None:
    with _at_revision("a1f6c3e8d590") as (conn, config):
        line = {"outcome": "No match", "target": "94 collections", "reason": "none"}
        conn.exec_driver_sql(
            "INSERT INTO job_runs (id, kind, started_at, event, summary, total, "
            "log_total, cleared) VALUES ('run', 'bulk_theme', '2026-11-20', "
            "'theme.completed', ?, 95, 3, 0), ('quiet', 'backup', '2026-11-19', "
            "'backup.completed', '{}', 0, 0, 0)",
            (
                json.dumps(
                    {
                        "done": 95,
                        "no_match": 94,
                        "skipped": 1,
                        "errors": 0,
                        "log_outcomes": {"No match": 1, "Skipped": 1, "Started": 1},
                        "log": line,
                    }
                ),
            ),
        )
        conn.exec_driver_sql(
            "INSERT INTO job_log_lines (run_id, ordinal, outcome, entry) "
            "VALUES ('run', 0, 'No match', ?)",
            (json.dumps(line),),
        )

        command.upgrade(config, "b7d2f9a4c681")

        summaries = {
            run_id: json.loads(summary)
            for run_id, summary in conn.exec_driver_sql(
                "SELECT id, summary FROM job_runs"
            ).all()
        }
        assert summaries["run"] == {
            "done": 95,
            "log_outcomes": {"No match": 1, "Skipped": 1, "Started": 1},
            "log_targets": {"No match": 94, "Skipped": 1, "Started": 1},
            "log": line,
        }
        assert summaries["quiet"] == {"log_targets": {}}


def test_slots_and_themes_become_assets_with_deliveries() -> None:
    with _at_revision("b7d2f9a4c681") as (conn, config):
        conn.exec_driver_sql(
            "INSERT INTO media_servers (id, key, title, server_type, identity, "
            "position) VALUES (1, 'plex', 'Plex', 'plex', 'plex:a', 0), "
            "(2, 'plex2', 'Plex 2', 'plex', 'plex:b', 1)"
        )
        _insert(conn, "libraries", id="1:1", server_id=1, title="Movies")
        _insert(conn, "libraries", id="2:1", server_id=2, title="Movies 2")
        conn.exec_driver_sql(
            "INSERT INTO media_items (id, media_type, title, monitored, "
            "folder_path, youtube_id, youtube_id_source, theme_file_hash, "
            "theme_file_mtime_ns, theme_file_size, theme_selection_hash, "
            "theme_provenance_cleared) VALUES (1, 'movie', 'Alien', 1, "
            "'/movies/Alien', 'yt-alien', 'download', 'other', 5, 6, 'theme', 0), "
            "(2, 'show', 'Firefly', 1, '/shows/Firefly', NULL, NULL, 'unselected', "
            "7, 8, NULL, 0), "
            # A source the old schema kept without its video.
            "(3, 'movie', 'Heat', 1, NULL, NULL, 'download', NULL, NULL, NULL, "
            "NULL, 0)"
        )
        conn.exec_driver_sql(
            "UPDATE media_items SET theme_file_duration = 30 WHERE id = 2"
        )
        _insert(conn, "seasons", id=1, media_item_id=2, season_num=1, file_count=1)
        conn.exec_driver_sql(
            "INSERT INTO art_slots (id, media_item_id, art_type, url, file_hash, "
            "phash, width, height, file_mtime_ns, file_size, selection_hash, "
            "generated_title_only) VALUES (1, 1, 'poster', "
            "'https://image.tmdb.org/t/p/original/a.jpg', 'poster', ?, 1000, "
            "1500, 1, 2, 'poster', 0)",
            ("a" * 64,),
        )
        conn.exec_driver_sql(
            "INSERT INTO art_slots (id, season_id, art_type, url, file_hash, "
            "selection_hash, generated_title_only) VALUES (3, 1, 'season_poster', "
            "'https://image.tmdb.org/t/p/original/s1.jpg', 's1', 's1', 0)"
        )
        conn.exec_driver_sql(
            "INSERT INTO media_collections (id, title, kind, order_type, "
            "visible_home, visible_shared, visible_library, child_count, monitored, "
            "deselected, unsynced, last_synced_at, thumb_url, art_url, youtube_id, "
            "youtube_id_source, server_theme_id) VALUES (2, 'Saga', 'regular', "
            "'release.asc', 0, 0, 0, 0, 1, 0, 0, '2026-11-20', "
            "'http://plex/thumb/1', 'http://plex/art/1', 'yt-saga', 'themerrdb', "
            "'/theme/1')"
        )
        conn.exec_driver_sql(
            "INSERT INTO collection_libraries (id, collection_id, library_id, "
            "media_type, server_id, server_item_id) VALUES "
            "(1, 2, '1:1', 'movie', 1, 'box'), "
            "(2, 2, '2:1', 'movie', 2, 'box2')"
        )
        conn.exec_driver_sql(
            "INSERT INTO art_slots (id, collection_id, art_type, url, poster_style, "
            "file_hash, phash, width, height, file_mtime_ns, file_size, "
            "generated_title_only) VALUES (2, 2, 'poster', "
            "'https://image.tmdb.org/t/p/original/s.jpg', 'individual', 'up', ?, "
            "1000, 1500, 1, 2, 0)",
            ("b" * 64,),
        )

        command.upgrade(config, "c3e8a1f5d927")

        assets = {
            (
                "item"
                if row[0] is not None
                else "season"
                if row[1] is not None
                else "collection",
                row[0] or row[1] or row[2],
                row[3],
            ): row[4:]
            for row in conn.exec_driver_sql(
                "SELECT media_item_id, season_id, collection_id, kind, status, "
                "content_hash, duration, id FROM assets"
            )
        }
        # The poster file is the selection's; the theme file was replaced.
        assert assets["item", 1, "poster"][:2] == ("complete", "poster")
        assert assets["item", 1, "background"][:2] == ("missing", None)
        assert assets["item", 1, "theme"][:2] == ("partial", "theme")
        # An unselected local theme keeps its duration on the file delivery only.
        assert assets["item", 2, "theme"][:3] == ("partial", None, None)
        assert conn.exec_driver_sql(
            "SELECT duration FROM asset_deliveries WHERE asset_id = ?",
            (assets["item", 2, "theme"][3],),
        ).one() == (30,)
        # Season poster migrates with its local file delivery.
        assert assets["season", 1, "season_poster"][:2] == ("complete", "s1")
        # The uploaded poster is on the collection's copies; only lead gets ref.
        assert assets["collection", 2, "poster"][:2] == ("complete", "up")
        # An image the server shows that Overture never chose starts the asset.
        assert assets["collection", 2, "background"][:2] == ("partial", None)
        # A Plex theme Overture uploaded is named by its video, on every copy.
        assert assets["collection", 2, "theme"][:2] == (
            "complete",
            "youtube:yt-saga",
        )
        assert assets["item", 3, "theme"][:2] == ("missing", None)
        assert conn.exec_driver_sql(
            "SELECT youtube_id_source, theme_found_by FROM assets WHERE id = ?",
            (assets["collection", 2, "theme"][3],),
        ).one() == ("download", "themerrdb")
        theme_deliveries = conn.exec_driver_sql(
            "SELECT server_id, server_item_id, channel, observed_hash, observed_ref "
            "FROM asset_deliveries WHERE asset_id = ? ORDER BY server_id",
            (assets["collection", 2, "theme"][3],),
        ).all()
        assert theme_deliveries == [
            (1, "box", "upload", "youtube:yt-saga", "/theme/1"),
            (2, "box2", "upload", "youtube:yt-saga", None),
        ]


def test_assets_without_folders_or_on_other_servers_convert() -> None:
    with _at_revision("b7d2f9a4c681") as (conn, config):
        conn.exec_driver_sql(
            "INSERT INTO media_servers (id, key, title, server_type, identity, "
            "position) VALUES (1, 'plex', 'Plex', 'plex', 'plex:a', 0), "
            "(2, 'jellyfin', 'Jellyfin', 'jellyfin', 'jf:a', 1), "
            "(3, 'emby', 'Emby', 'emby', 'emby:a', 2)"
        )
        _insert(conn, "libraries", id="2:1", server_id=2, title="Movies")
        _insert(conn, "libraries", id="3:1", server_id=3, title="Movies")
        _insert(conn, "media_items", id=1, title="Heat")
        _insert(conn, "media_items", id=2, title="Ronin")
        conn.exec_driver_sql(
            "UPDATE media_items SET folder_path = '/m/Ronin' WHERE id = 2"
        )
        conn.exec_driver_sql(
            "INSERT INTO art_slots (id, media_item_id, art_type, url, "
            "generated_title_only) VALUES (1, 1, 'poster', "
            "'https://image.tmdb.org/t/p/original/h.jpg', 0)"
        )
        # A file in the folder that nothing selects.
        conn.exec_driver_sql(
            "INSERT INTO art_slots (id, media_item_id, art_type, file_hash, "
            "file_mtime_ns, file_size, generated_title_only) "
            "VALUES (2, 2, 'poster', 'found', 3, 4, 0)"
        )
        conn.exec_driver_sql(
            "INSERT INTO media_collections (id, title, kind, order_type, "
            "visible_home, visible_shared, visible_library, child_count, monitored, "
            "deselected, unsynced, thumb_url, youtube_id, youtube_id_source, "
            "theme_file_hash, theme_file_mtime_ns, theme_file_size, "
            "theme_file_duration) VALUES "
            "(1, 'Saga', 'regular', 'release.asc', 0, 0, 0, 0, 1, 0, 0, "
            "'/jf/thumb', 'yt-saga', 'overturedb', 'audio', 5, 6, 30), "
            "(2, 'Withheld', 'regular', 'release.asc', 0, 0, 0, 0, 1, 0, 0, "
            "NULL, NULL, NULL, NULL, NULL, NULL, NULL)"
        )
        conn.exec_driver_sql(
            "INSERT INTO collection_libraries (id, collection_id, library_id, "
            "media_type, server_id, server_item_id) VALUES "
            "(1, 1, '2:1', 'movie', 2, 'jf-box'), (2, 1, '3:1', 'movie', 3, 'em-box')"
        )
        conn.exec_driver_sql(
            "INSERT INTO art_slots (id, collection_id, art_type, url, poster_style, "
            "file_hash, generated_title_only) VALUES (3, 1, 'poster', "
            "'https://image.tmdb.org/t/p/original/s.jpg', 'individual', 'up', 0), "
            "(4, 2, 'poster', 'https://image.tmdb.org/t/p/original/w.jpg', "
            "'individual', 'kept', 0)"
        )

        command.upgrade(config, "c3e8a1f5d927")

        assets = Table("assets", MetaData(), autoload_with=conn)

        def asset(owner: str, owner_id: int, kind: str) -> tuple[object, ...]:
            return conn.execute(
                assets.select()
                .with_only_columns(assets.c.id, assets.c.status, assets.c.content_hash)
                .where(assets.c[owner] == owner_id, assets.c.kind == kind)
            ).one()

        def deliveries(asset_id: object) -> list[tuple[object, ...]]:
            return [
                tuple(row)
                for row in conn.exec_driver_sql(
                    "SELECT server_id, channel, observed_hash, observed_ref, "
                    "file_mtime_ns, duration FROM asset_deliveries "
                    "WHERE asset_id = ? ORDER BY server_id",
                    (asset_id,),
                )
            ]

        # Without a folder, the selection alone completes a title's art.
        heat = asset("media_item_id", 1, "poster")
        assert heat[1:] == ("complete", None)
        assert deliveries(heat[0]) == []
        # A file nothing selects is seen, but is no content.
        ronin = asset("media_item_id", 2, "poster")
        assert ronin[1:] == ("partial", None)
        assert deliveries(ronin[0]) == [(None, "file", "found", None, 3, None)]
        # Jellyfin is this collection's lead copy, though not the first server.
        poster = asset("collection_id", 1, "poster")
        assert poster[1:] == ("complete", "up")
        assert deliveries(poster[0]) == [
            (2, "upload", "up", "/jf/thumb", None, None),
            (3, "upload", "up", None, None, None),
        ]
        # Jellyfin keeps the theme in the collection's folder; Emby keeps none.
        theme = asset("collection_id", 1, "theme")
        assert theme[1:] == ("complete", "audio")
        assert deliveries(theme[0]) == [(2, "file", "audio", None, 5, 30)]
        # A collection without a copy is complete on its selection alone.
        assert asset("collection_id", 2, "poster")[1:] == ("complete", "kept")


def test_task_schedules_move_into_saved_schedules() -> None:
    with _at_revision("c3e8a1f5d927") as (conn, config):
        conn.exec_driver_sql(
            "INSERT INTO task_schedule (task_name, enabled, cron_expression, "
            "payload, updated_at) VALUES "
            "('backup', 1, '0 4 * * *', '{\"retention\":{\"latest\":5}}', "
            "'2026-01-02 00:00:00.000000'), "
            "('catalog', 0, '', '{}', NULL), "
            "('value 1', 0, '', '{}', NULL)"
        )

        command.upgrade(config, "d4f9a2b6e831")

        assert "task_schedule" not in inspect(conn).get_table_names()
        rows = conn.exec_driver_sql(
            "SELECT kind, name, enabled, cron_expression, payload "
            "FROM saved_schedules ORDER BY kind"
        ).all()
        assert rows == [
            ("backup", "backup", 1, "0 4 * * *", '{"retention":{"latest":5}}'),
            ("catalog", "catalog", 0, "0 0 * * *", "{}"),
        ]


def test_the_global_collection_formats_widen_to_a_groups() -> None:
    def lengths(conn: Connection) -> dict[str, int | None]:
        return {
            column["name"]: column["type"].length
            if isinstance(column["type"], String)
            else 0
            for column in inspect(conn).get_columns("app_settings")
            if column["name"]
            in {"collection_sort_title_format", "collection_summary_format"}
        }

    with _at_revision("d4f9a2b6e831") as (conn, config):
        assert lengths(conn) == {
            "collection_sort_title_format": 200,
            "collection_summary_format": 2000,
        }

        command.upgrade(config, "2d3465b91d26")
        assert lengths(conn) == {
            "collection_sort_title_format": SORT_TITLE_FORMAT_LENGTH,
            "collection_summary_format": SUMMARY_FORMAT_LENGTH,
        }


def test_replace_existing_becomes_where_current_selection_stands() -> None:
    def payload(**fields: object) -> str:
        return json.dumps({"library_ids": ["1:movies"], **fields})

    def payloads(conn: Connection) -> list[dict[str, object]]:
        return [
            json.loads(stored)
            for (stored,) in conn.exec_driver_sql(
                "SELECT payload FROM saved_schedules ORDER BY id"
            ).all()
        ]

    art = {"art_types": ["poster"], "threshold": -1}
    with _at_revision("2d3465b91d26") as (conn, config):
        for schedule_id, kind, stored in (
            (
                1,
                "assets",
                payload(
                    overwrite_existing=False,
                    art={**art, "source_order": ["overturedb", "local_art_matching"]},
                    themes={"source_order": ["themerrdb"]},
                ),
            ),
            (
                2,
                "assets",
                payload(
                    overwrite_existing=True,
                    art=None,
                    themes={"source_order": ["overturedb", "youtube_search"]},
                ),
            ),
            (3, "sync", payload(include_collections=True)),
        ):
            conn.exec_driver_sql(
                "INSERT INTO saved_schedules (id, kind, name, cron_expression, "
                "enabled, payload, state, created_at, updated_at) VALUES "
                "(?, ?, ?, '0 3 * * *', 1, ?, '{}', '2026-01-01', '2026-01-01')",
                (schedule_id, kind, f"run {schedule_id}", stored),
            )

        command.upgrade(config, "c6e2a8f4d913")
        assert payloads(conn) == [
            {
                "library_ids": ["1:movies"],
                "art": {
                    **art,
                    "source_order": [
                        "current_selection",
                        "overturedb",
                        "local_art_matching",
                    ],
                },
                "themes": {"source_order": ["current_selection", "themerrdb"]},
            },
            {
                "library_ids": ["1:movies"],
                "art": None,
                "themes": {
                    "source_order": [
                        "overturedb",
                        "youtube_search",
                        "current_selection",
                    ]
                },
            },
            {"library_ids": ["1:movies"], "include_collections": True},
        ]


def test_resolutions_become_terms() -> None:
    with _at_revision("c6e2a8f4d913") as (conn, config):
        _insert(conn, "media_items", id=1, title="Sharp", resolution="4k")
        _insert(conn, "media_items", id=2, title="Also sharp", resolution="4k")
        _insert(conn, "media_items", id=3, title="Unread")
        _insert(
            conn, "media_items", id=4, media_type="show", title="Blank", resolution=""
        )
        _insert(conn, "terms", id=1, kind="genre", name="Drama")
        _insert(conn, "media_item_terms", media_item_id=1, kind="genre", term_id=1)

        command.upgrade(config, "b4d7e2a9c615")
        assert conn.exec_driver_sql(
            "SELECT l.media_item_id, l.kind, l.position, t.name "
            "FROM media_item_terms AS l JOIN terms AS t ON t.id = l.term_id "
            "ORDER BY l.media_item_id, l.kind"
        ).all() == [
            (1, "genre", 0, "Drama"),
            (1, "resolution", 0, "4k"),
            (2, "resolution", 0, "4k"),
        ]
        assert conn.exec_driver_sql(
            "SELECT COUNT(*) FROM terms WHERE kind = 'resolution'"
        ).all() == [(1,)]
        assert not conn.exec_driver_sql(
            "SELECT 1 FROM sqlite_schema WHERE name = 'media_item_terms' "
            "AND sql NOT LIKE '%WITHOUT ROWID%'"
        ).all()


def test_server_copies_gain_image_versions() -> None:
    with _at_revision("b4d7e2a9c615") as (conn, config):
        conn.exec_driver_sql(
            "INSERT INTO media_servers (id, key, title, identity) "
            "VALUES (1, 'jelly', 'Jelly', 'jellyfin:jelly')"
        )
        conn.exec_driver_sql(
            "INSERT INTO libraries (id, media_type, title, server_id) "
            "VALUES ('1:shows', 'show', 'Shows', 1)"
        )
        _insert(conn, "media_items", id=1, media_type="show", title="Show")
        conn.exec_driver_sql(
            "INSERT INTO media_item_copies (media_item_id, server_id, media_type, "
            "server_item_id, library_id, labels) "
            "VALUES (1, 1, 'show', 's1', '1:shows', '[]')"
        )
        _insert(conn, "seasons", id=10, media_item_id=1, season_num=1, file_count=3)
        _insert(conn, "season_copies", season_id=10, server_id=1, server_item_id="x10")

        command.upgrade(config, "d2f8a4c6e913")
        # Only a sync knows what a server shows.
        assert conn.exec_driver_sql(
            "SELECT server_item_id, poster_version, background_version "
            "FROM media_item_copies"
        ).all() == [("s1", None, None)]
        assert conn.exec_driver_sql(
            "SELECT server_item_id, poster_version FROM season_copies"
        ).all() == [("x10", None)]


def _franchise_criteria(*franchises: int) -> str:
    return json.dumps(
        {
            "mode": "any",
            "conditions": [
                {
                    "kind": "source",
                    "operator": "is",
                    "source": {"type": "tmdb_collection", "collection_id": franchise},
                }
                for franchise in franchises
            ],
            "groups": [],
        }
    )


def test_a_collection_naming_several_franchises_is_none_of_them() -> None:
    with _at_revision("d2f8a4c6e913") as (conn, config):
        _insert(
            conn, "media_servers", id=1, key="plex", title="Plex", identity="plex:plex"
        )
        _insert(conn, "libraries", id="1:1", title="Movies", server_id=1)
        conn.exec_driver_sql(
            "INSERT INTO media_collections (id, title, kind, order_type, "
            "visible_home, visible_shared, visible_library, child_count, monitored, "
            "deselected, unsynced, tmdb_collection_id) VALUES "
            "(1, 'Alien / Predator', 'regular', 'release.asc', 0, 0, 0, 0, 1, 0, 0, "
            "399), "
            "(2, 'Alien', 'regular', 'release.asc', 0, 0, 0, 0, 1, 0, 0, 8091), "
            "(3, 'Chosen', 'regular', 'release.asc', 0, 0, 0, 0, 1, 0, 0, 1241)"
        )
        conn.exec_driver_sql(
            "INSERT INTO collection_libraries (id, collection_id, library_id, "
            "media_type, server_id, criteria) VALUES (?, ?, '1:1', 'movie', 1, ?)",
            (1, 1, _franchise_criteria(8091, 399, 115762)),
        )
        conn.exec_driver_sql(
            "INSERT INTO collection_libraries (id, collection_id, library_id, "
            "media_type, server_id, criteria) VALUES (?, ?, '1:1', 'movie', 1, ?)",
            (2, 2, _franchise_criteria(8091)),
        )
        # A franchise chosen in its settings, not the lowest its criteria name.
        conn.exec_driver_sql(
            "INSERT INTO collection_libraries (id, collection_id, library_id, "
            "media_type, server_id, criteria) VALUES (?, ?, '1:1', 'movie', 1, ?)",
            (3, 3, _franchise_criteria(10, 1241)),
        )
        # The franchise is named in a nested group, beside another source.
        nested = {
            "mode": "all",
            "conditions": [
                {
                    "kind": "source",
                    "operator": "is",
                    "source": {"type": "tmdb_list", "list_id": 5},
                }
            ],
            "groups": [json.loads(_franchise_criteria(8091, 399))],
        }
        _insert(conn, "media_collections", id=4, title="Nested", tmdb_collection_id=399)
        conn.exec_driver_sql(
            "INSERT INTO collection_libraries (id, collection_id, library_id, "
            "media_type, server_id, criteria) VALUES (?, ?, '1:1', 'movie', 1, ?)",
            (4, 4, json.dumps(nested)),
        )

        command.upgrade(config, "a7e3c5f9b241")
        assert conn.exec_driver_sql(
            "SELECT id, tmdb_collection_id FROM media_collections ORDER BY id"
        ).all() == [(1, None), (2, 8091), (3, 1241), (4, None)]


def test_a_collection_or_set_keeps_the_preset_item_it_was_saved_from() -> None:
    with _at_revision("a7e3c5f9b241") as (conn, config):
        _insert(conn, "collection_groups", id=1, name="Decades")
        _insert(conn, "media_collections", id=1, title="Christmas", group_id=1)

        command.upgrade(config, "b9d4f2a7e135")
        conn.exec_driver_sql(
            "INSERT INTO preset_uses (preset_id, item, definition, collection_id) "
            "VALUES ('holidays', 'Christmas', '{\"title\": \"Christmas\"}', 1)"
        )
        conn.exec_driver_sql(
            "INSERT INTO preset_uses (preset_id, item, definition, group_id) "
            "VALUES ('decades', 'Decades', '{\"name\": \"Decades\"}', 1)"
        )
        # Each names one collection or one group, never both or neither.
        with pytest.raises(IntegrityError):
            conn.exec_driver_sql(
                "INSERT INTO preset_uses (preset_id, item, definition) "
                "VALUES ('holidays', 'Easter', '{}')"
            )
        assert conn.exec_driver_sql(
            "SELECT preset_id, collection_id, group_id FROM preset_uses ORDER BY id"
        ).all() == [("holidays", 1, None), ("decades", None, 1)]


def test_a_separated_group_holds_the_sort_title_it_gave_unsaid() -> None:
    with _at_revision("b9d4f2a7e135") as (conn, config):
        conn.exec_driver_sql(
            "INSERT INTO collection_groups (id, name, separator, sort_title_format) "
            "VALUES (1, 'Franchises', 1, NULL), (2, 'Plain', 0, NULL), "
            "(3, 'Own', 1, '+{title}')"
        )

        command.upgrade(config, "c2e7a4f9d816")
        assert conn.exec_driver_sql(
            "SELECT name, sort_title_format FROM collection_groups ORDER BY id"
        ).all() == [
            ("Franchises", "{group} {title}"),
            ("Plain", None),
            ("Own", "+{title}"),
        ]


def test_titles_gain_local_stream_metadata() -> None:
    with _at_revision("c2e7a4f9d816") as (conn, config):
        _insert(conn, "media_items", id=1, title="Movie")
        _insert(conn, "media_items", id=2, media_type="show", title="Show")

        command.upgrade(config, "d4e8b2c7a913")
        conn.exec_driver_sql(
            "UPDATE media_items SET hdr = 1, dolby_vision = 1, hdr10_plus = 0, "
            "atmos = 1, file_size_bytes = 5000000000, bitrate_kbps = 25000 WHERE id = 1"
        )
        conn.exec_driver_sql("UPDATE media_items SET hdr = 1, atmos = 0 WHERE id = 2")
        # Movies may hold file sizes, shows may not.
        with pytest.raises(IntegrityError):
            conn.exec_driver_sql(
                "UPDATE media_items SET file_size_bytes = 100 WHERE id = 2"
            )
        _insert(conn, "terms", id=1, kind="audio_language", name="English")
        _insert(
            conn, "media_item_terms", media_item_id=1, kind="audio_language", term_id=1
        )


def test_runs_log_lines_and_rules_admit_only_known_kinds_and_outcomes() -> None:
    with _at_revision("d4e8b2c7a913") as (conn, config):
        conn.exec_driver_sql(
            "INSERT INTO job_runs (id, kind, started_at, event, summary, total, "
            "log_total, cleared) VALUES ('run-1', 'sync', '2026-01-01 00:00:00', "
            "'sync.completed', '{}', 0, 1, 0)"
        )
        _insert(conn, "job_log_lines", run_id="run-1", outcome="No match")
        conn.exec_driver_sql(
            "INSERT INTO job_runs (id, kind, started_at, event, summary, total, "
            "log_total, cleared) VALUES ('old', 'public_dataset_sync', "
            "'2026-01-01 00:00:00', 'public-dataset.completed', '{}', 0, 1, 0)"
        )
        _insert(conn, "job_log_lines", run_id="old", outcome="Added")
        _insert(conn, "job_log_lines", run_id="run-1", ordinal=1, outcome="Done")
        _insert(conn, "notification_rules", kind="backup", failed=1, completed="never")
        _insert(
            conn, "notification_rules", kind="everything", failed=1, completed="never"
        )

        command.upgrade(config, "f9c2a7d4b318")
        # Rows naming what Overture does not know go; the rest stay.
        assert conn.exec_driver_sql("SELECT id FROM job_runs").scalars().all() == [
            "run-1"
        ]
        assert conn.exec_driver_sql(
            "SELECT run_id, ordinal FROM job_log_lines"
        ).all() == [("run-1", 0)]
        assert conn.exec_driver_sql(
            "SELECT kind FROM notification_rules"
        ).scalars().all() == ["backup"]
        assert conn.exec_driver_sql("SELECT kind FROM job_runs").scalar() == "sync"
        assert (
            conn.exec_driver_sql("SELECT outcome FROM job_log_lines").scalar()
            == "No match"
        )
        for statement in (
            "UPDATE job_runs SET kind = 'public_dataset_sync'",
            "UPDATE job_log_lines SET outcome = 'Done'",
            "UPDATE notification_rules SET kind = 'everything'",
        ):
            with pytest.raises(IntegrityError):
                conn.exec_driver_sql(statement)


def test_a_custom_set_value_holds_its_criteria_per_media_type() -> None:
    rocky: dict[str, object] = {"mode": "all", "conditions": [], "groups": []}
    value: dict[str, object] = {"name": "Rocky", "criteria": rocky}

    def generator(*library_ids: str) -> str:
        return json.dumps(
            {
                "dimension": "custom",
                "library_ids": list(library_ids),
                "custom_values": [value],
            }
        )

    with _at_revision("f9c2a7d4b318") as (conn, config):
        _insert(
            conn, "media_servers", id=1, key="plex", title="Plex", identity="plex:plex"
        )
        _insert(conn, "libraries", id="1:1", title="Movies", server_id=1)
        _insert(
            conn, "libraries", id="1:2", media_type="show", title="Shows", server_id=1
        )
        conn.exec_driver_sql(
            "INSERT INTO collection_groups (id, name, separator, generator) "
            "VALUES (1, 'Movies', 0, ?), (2, 'Both', 0, ?), (3, 'Gone', 0, ?), "
            "(4, 'Decades', 0, ?)",
            (
                generator("1:1"),
                generator("1:1", "1:2"),
                generator("9:9"),
                json.dumps({"dimension": "decade", "library_ids": ["1:1"]}),
            ),
        )
        conn.exec_driver_sql(
            "INSERT INTO preset_uses (preset_id, item, definition, group_id) "
            "VALUES ('universes', 'Movies', ?, 1)",
            (
                json.dumps(
                    {
                        "name": "Movies",
                        "generator": {
                            "dimension": "custom",
                            "media_types": ["show"],
                            "custom_values": [value],
                        },
                    }
                ),
            ),
        )

        command.upgrade(config, "a4c9e1f7b362")

        def values() -> list[object]:
            return [
                json.loads(text).get("custom_values")
                for text in conn.exec_driver_sql(
                    "SELECT generator FROM collection_groups ORDER BY id"
                ).scalars()
            ]

        assert values() == [
            [{"name": "Rocky", "criteria": {"movie": rocky}}],
            [{"name": "Rocky", "criteria": {"movie": rocky, "show": rocky}}],
            [{"name": "Rocky", "criteria": {"movie": rocky, "show": rocky}}],
            None,
        ]
        definition = json.loads(
            conn.exec_driver_sql("SELECT definition FROM preset_uses").scalar_one()
        )
        assert definition["generator"]["custom_values"] == [
            {"name": "Rocky", "criteria": {"show": rocky}}
        ]


def test_unsynced_collections_keep_their_members_chosen_in_overture() -> None:
    with _at_revision("a4c9e1f7b362") as (conn, config):
        conn.exec_driver_sql(
            "INSERT INTO media_collections (id, kind, title, order_type, "
            "visible_home, visible_shared, visible_library, child_count, monitored, "
            "unsynced, deselected) VALUES "
            "(1, 'regular', 'Saved', 'custom', 0, 0, 0, 2, 1, 1, 0), "
            "(2, 'regular', 'Synced', 'custom', 0, 0, 0, 2, 1, 0, 0)"
        )

        command.upgrade(config, "e7b3c9d2f415")
        assert conn.exec_driver_sql(
            "SELECT id, unsynced_members FROM media_collections ORDER BY id"
        ).all() == [(1, 1), (2, 0)]


def test_releases_become_the_days_they_name() -> None:
    with _at_revision("e7b3c9d2f415") as (conn, config):
        conn.exec_driver_sql(
            "INSERT INTO media_items (id, media_type, title, monitored, release_date, "
            "last_aired) VALUES (1, 'movie', 'Plex', 1, '2010-07-16', NULL), "
            "(2, 'movie', 'Jellyfin', 1, '2010-07-16', NULL), "
            "(3, 'movie', 'Unknown', 1, 'soon', NULL), "
            "(4, 'show', 'Undated', 1, NULL, '2019-05-19')"
        )

        command.upgrade(config, "c3f8a5d1e926")
        assert conn.exec_driver_sql(
            "SELECT id, release_date, last_aired FROM media_items ORDER BY id"
        ).all() == [
            (1, "2010-07-16", None),
            (2, "2010-07-16", None),
            (3, None, None),
            (4, None, "2019-05-19"),
        ]


def test_every_revision_has_a_test_here() -> None:
    """Each migration is exercised on rows as the app stores them, in this file."""
    tests = Path(__file__).read_text(encoding="utf-8")
    revisions = [
        script.revision
        for script in ScriptDirectory.from_config(alembic_config()).walk_revisions()
    ]
    assert revisions
    assert [revision for revision in revisions if revision not in tests] == []


def test_jobs_take_the_names_of_their_operations() -> None:
    def summary(kind: str, status: str) -> str:
        return json.dumps(
            {"finished_at": None, "job": {"kind": kind, "status": status}}
        )

    runs = (
        ("art", "bulk_art", "match.completed", "assets_art", "assets.art.completed"),
        (
            "themes",
            "bulk_theme",
            "theme.failed",
            "assets_themes",
            "assets.themes.failed",
        ),
        ("scan", "asset_scan", "assets.scan.progress", "renamer", "renamer.progress"),
        ("audit", "server_audit", "server.audit.stopped", "audit", "audit.stopped"),
        (
            "fix",
            "server_audit_fix",
            "server.audit.fix.completed",
            "audit_fix",
            "audit.fix.completed",
        ),
        ("sync", "sync", "sync.completed", "sync", "sync.completed"),
    )
    with _at_revision("c3f8a5d1e926") as (conn, config):
        for run_id, kind, event, *_ in runs:
            conn.exec_driver_sql(
                "INSERT INTO job_runs (id, kind, started_at, event, summary, total, "
                "log_total, cleared) VALUES (?, ?, '2026-01-01', ?, ?, 0, 0, 0)",
                (run_id, kind, event, summary(kind, event.rsplit(".", 1)[1])),
            )
        # A summary that names no job has no name to take.
        conn.exec_driver_sql(
            "INSERT INTO job_runs (id, kind, started_at, event, summary, total, "
            "log_total, cleared) VALUES ('bare', 'bulk_art', '2026-01-01', "
            "'match.failed', '{}', 0, 0, 0)"
        )
        _insert(
            conn, "notification_rules", kind="server_audit", failed=1, completed="never"
        )
        _insert(conn, "notification_rules", kind="backup", failed=1, completed="never")

        def stored() -> list[tuple[str, str, str]]:
            return [
                (kind, event, json.loads(data)["job"]["kind"])
                for kind, event, data in conn.exec_driver_sql(
                    "SELECT kind, event, summary FROM job_runs "
                    "WHERE id != 'bare' ORDER BY id"
                )
            ]

        def expected(at: int) -> list[tuple[str, str, str]]:
            """Each run's kind, event and summary's kind, from column *at* of `runs`."""
            return [(run[at], run[at + 1], run[at]) for run in sorted(runs)]

        command.upgrade(config, "b8d4f2a6c193")
        assert stored() == expected(3)
        assert conn.exec_driver_sql(
            "SELECT kind, event, summary FROM job_runs WHERE id = 'bare'"
        ).all() == [("assets_art", "assets.art.failed", "{}")]
        assert conn.exec_driver_sql(
            "SELECT kind FROM notification_rules ORDER BY kind"
        ).scalars().all() == ["audit", "backup"]
        for statement in (
            "UPDATE job_runs SET kind = 'bulk_art' WHERE id = 'art'",
            "UPDATE notification_rules SET kind = 'server_audit_fix'",
        ):
            with pytest.raises(IntegrityError):
                conn.exec_driver_sql(statement)


def test_a_backup_schedule_keeps_the_backups_of_recent_upgrades() -> None:
    retention = {"latest": 2, "daily": 7, "weekly": 4, "monthly": 6}
    with _at_revision("b8d4f2a6c193") as (conn, config):
        for schedule_id, kind, stored in (
            (1, "backup", {"retention": retention}),
            (2, "catalog", {"last_status": "never_synced"}),
            (3, "backup", {"retention": retention}),
        ):
            conn.exec_driver_sql(
                "INSERT INTO saved_schedules (id, kind, name, cron_expression, "
                "enabled, payload, state, created_at, updated_at) VALUES "
                "(?, ?, ?, '0 3 * * *', 1, ?, '{}', '2026-01-01', '2026-01-01')",
                (schedule_id, kind, f"{kind} {schedule_id}", json.dumps(stored)),
            )

        def payloads() -> list[object]:
            return [
                json.loads(payload)
                for payload in conn.exec_driver_sql(
                    "SELECT payload FROM saved_schedules ORDER BY id"
                ).scalars()
            ]

        command.upgrade(config, "e4a9c2f7b158")
        # The schedule takes the default as it is stored.
        assert payloads() == [
            {"retention": retention},
            {"last_status": "never_synced"},
            {"retention": retention},
        ]


def test_the_art_language_setting_is_renamed_and_mediux_art_turned_on() -> None:
    with _at_revision("c9e4f1b7a2d3") as (conn, config):
        _seed_settings(conn)
        command.upgrade(config, "c7e1a4d8b562")
        conn.exec_driver_sql("UPDATE app_settings SET tmdb_language_filter = 'all'")

        command.upgrade(config, "a9d4c6e1f837")
        assert conn.exec_driver_sql(
            "SELECT art_language_filter, mediux_art FROM app_settings"
        ).all() == [("all", 1)]
        with pytest.raises(IntegrityError, match="ck_app_settings_art_language_filter"):
            conn.exec_driver_sql("UPDATE app_settings SET art_language_filter = 'sv'")


def test_request_root_folder_settings_are_dropped() -> None:
    with _at_revision("c9e4f1b7a2d3") as (conn, config):
        _seed_settings(conn)
        command.upgrade(config, "e4a9c2f7b158")
        conn.exec_driver_sql(
            "UPDATE app_settings SET radarr_root_folder = '/movies', "
            "sonarr_root_folder = '/tv'"
        )

        def columns() -> set[str]:
            return {
                column["name"] for column in inspect(conn).get_columns("app_settings")
            }

        before = columns()

        command.upgrade(config, "c3f7a1e9d264")
        assert before - columns() == {"radarr_root_folder", "sonarr_root_folder"}
        assert conn.exec_driver_sql("SELECT tmdb_region FROM app_settings").all() == [
            ("US",)
        ]


def _seed_show(conn: Connection) -> None:
    """Store show 5 with its season 3, which holds 8 episodes."""
    _insert(conn, "media_items", id=5, media_type="show", title="Dark", monitored=1)
    _insert(conn, "seasons", id=7, media_item_id=5, season_num=3, file_count=8)


def test_a_seasons_episode_count_keeps_its_value_and_indexes() -> None:
    def indexes(conn: Connection) -> dict[str | None, list[str | None]]:
        return {
            index["name"]: index["column_names"]
            for index in inspect(conn).get_indexes("seasons")
            if len(index["column_names"]) > 1 and not index["unique"]
        }

    with _at_revision("c3f7a1e9d264") as (conn, config):
        _seed_show(conn)
        command.upgrade(config, "d6a2e8c4f017")
        assert conn.exec_driver_sql("SELECT episode_count FROM seasons").scalar() == 8
        assert indexes(conn) == {
            "ix_seasons_item_episodes": ["media_item_id", "episode_count"],
            "ix_seasons_item_number_episodes": [
                "media_item_id",
                "season_num",
                "episode_count",
            ],
        }


def test_stored_audit_results_name_the_page_of_what_they_compared() -> None:
    season = {"kind": "art", "item_id": 5, "season_id": 7, "art_type": "season_poster"}
    gone = {"kind": "theme", "item_id": 6, "season_id": None, "art_type": "theme"}
    collection = {"kind": "art", "collection_id": 2, "art_type": "poster"}
    issue = {"current_path": "/media/a.jpg"}
    with _at_revision("c3f7a1e9d264") as (conn, config):
        _seed_show(conn)
        command.upgrade(config, "d6a2e8c4f017")
        stored = [
            ("audit", season),
            ("audit", gone),
            ("audit", collection),
            ("renamer", issue),
        ]
        for number, (kind, payload) in enumerate(stored):
            conn.exec_driver_sql(
                "INSERT INTO job_runs (id, kind, started_at, event, summary, total, "
                "log_total, cleared) VALUES (?, ?, '2026-12-01', 'finished', '{}', "
                "1, 0, 0)",
                (str(number), kind),
            )
            _insert(
                conn, "job_results", run_id=str(number), payload=json.dumps(payload)
            )

        def payloads() -> list[object]:
            return [
                json.loads(payload)
                for payload in conn.exec_driver_sql(
                    "SELECT payload FROM job_results ORDER BY run_id"
                ).scalars()
            ]

        command.upgrade(config, "f1b7d3e9a5c2")
        nowhere = {"media_type": None, "season_num": None}
        assert payloads() == [
            season | {"media_type": "show", "season_num": 3},
            gone | nowhere,
            collection | nowhere,
            issue,
        ]


def test_every_titles_credits_are_read_again() -> None:
    with _at_revision("f1b7d3e9a5c2") as (conn, config):
        conn.exec_driver_sql(
            "INSERT INTO media_servers (id, title, server_type, identity) "
            "VALUES (1, 'Jellyfin', 'jellyfin', 'jellyfin')"
        )
        for number, media_type in enumerate(("movie", "show"), start=1):
            conn.exec_driver_sql(
                "INSERT INTO libraries (id, media_type, server_id, title) "
                "VALUES (?, ?, 1, 'Library')",
                (f"1:{number}", media_type),
            )
            _insert(
                conn, "media_items", id=number, media_type=media_type, title="Title"
            )
            _insert(
                conn,
                "media_item_copies",
                media_item_id=number,
                server_id=1,
                media_type=media_type,
                server_item_id="item",
                library_id=f"1:{number}",
                director_etag="v1" if media_type == "movie" else None,
            )

        command.upgrade(config, "a8c5e2f7b196")
        assert conn.exec_driver_sql(
            "SELECT credits_etag FROM media_item_copies"
        ).scalars().all() == [None, None]


def test_a_collections_templates_and_dates_live_in_its_rule() -> None:
    with _at_revision("a8c5e2f7b196") as (conn, config):
        for number, title, sort_format, when_inactive in (
            (1, "Own", "01_{title}", True),
            (2, "Inherits", None, None),
            (3, "Unmanaged", "{{Old}}", None),
        ):
            _insert(
                conn,
                "media_collections",
                id=number,
                title=title,
                sort_title="{Old}",
                sort_title_format=sort_format,
                active_start_mmdd="12-01" if number == 1 else None,
                active_end_mmdd="12-31" if number == 1 else None,
                delete_when_inactive=when_inactive,
            )
        conn.exec_driver_sql(
            "INSERT INTO collection_rules (id, collection_id, smart, "
            "sort_title_format, delete_when_inactive) "
            "VALUES (1, 1, 0, 'other', 0), (2, 2, 0, '02_{title}', 1)"
        )

        command.upgrade(config, "b3d9f6a2c471")
        assert [
            tuple(row)
            for row in conn.exec_driver_sql(
                "SELECT sort_title_format, active_start_mmdd, active_end_mmdd, "
                "delete_when_inactive FROM collection_rules ORDER BY id"
            )
        ] == [("01_{title}", "12-01", "12-31", 1), ("02_{title}", None, None, 1)]


def test_owners_and_creation_dates_are_required() -> None:
    with _at_revision("b3d9f6a2c471") as (conn, config):
        synced = "2026-01-02 03:04:05.000000"
        conn.exec_driver_sql(
            "INSERT INTO media_servers (id, title, server_type, identity) "
            "VALUES (1, 'Plex', 'plex', 'plex')"
        )
        _insert(conn, "media_items", id=1, title="Alien", last_synced_at=synced)
        _insert(conn, "media_collections", id=1, title="Saga", updated_at=synced)
        for identity, item, collection in (
            ("title", 1, None),
            ("collection", None, 1),
            ("neither", None, None),
            ("both", 1, 1),
        ):
            conn.exec_driver_sql(
                "INSERT INTO download_jobs (id, media_item_id, collection_id, "
                "job_type, status, progress_percent, created_at) "
                "VALUES (?, ?, ?, 'art', 'pending', 0, ?)",
                (identity, item, collection, synced),
            )
        conn.exec_driver_sql(
            "INSERT INTO job_runs (id, kind, started_at, event, summary, total, "
            "log_total, cleared) VALUES ('run', 'audit', ?, 'audit', '{}', 0, 2, 0)",
            (synced,),
        )
        conn.exec_driver_sql(
            "INSERT INTO job_log_lines (run_id, ordinal, outcome, server_id, entry) "
            "VALUES ('run', 0, 'Started', 1, '{}'), ('run', 1, 'Started', 9, '{}')"
        )

        command.upgrade(config, "c7e1a4d8b562")
        for dates in (
            "SELECT created_at FROM media_items",
            "SELECT created_at FROM media_collections",
        ):
            assert conn.exec_driver_sql(dates).scalar() == synced
        assert set(conn.exec_driver_sql("SELECT id FROM download_jobs").scalars()) == {
            "title",
            "collection",
        }
        assert list(
            conn.exec_driver_sql(
                "SELECT server_id FROM job_log_lines ORDER BY ordinal"
            ).scalars()
        ) == [1, None]
        with pytest.raises(IntegrityError, match="ck_download_jobs_owner"):
            conn.exec_driver_sql("UPDATE download_jobs SET media_item_id = NULL")


def test_a_group_out_of_the_sync_gets_no_schedule_and_names_never_clash() -> None:
    with _at_revision("c9e4f1b7a2d3") as (conn, config):
        _seed_settings(conn)
        conn.exec_driver_sql(
            "INSERT INTO collection_groups (id, server_type, name, separator, "
            "sync_enabled, sync_schedule) VALUES "
            "(1, 'plex', 'Ungrouped', 0, 0, NULL), "
            "(2, 'plex', 'Sagas', 0, 1, '0 4 * * *')"
        )
        conn.exec_driver_sql(
            "INSERT INTO saved_schedules (kind, name, enabled, cron_expression, "
            "payload, state, created_at, updated_at) VALUES ('sync', "
            "'Collections (0 4 * * *)', 1, '0 5 * * *', '{}', '{}', "
            "'2026-01-01', '2026-01-01')"
        )

        command.upgrade(config, "b4d7e2a9c815")

        assert conn.exec_driver_sql(
            "SELECT name, cron_expression FROM saved_schedules ORDER BY id"
        ).all() == [
            ("Collections (0 4 * * *)", "0 5 * * *"),
            ("Collections (0 4 * * *) (collections)", "0 4 * * *"),
        ]


def test_a_group_takes_back_the_separator_it_lost() -> None:
    with _at_revision("c9e4f1b7a2d3") as (conn, config):
        _seed_settings(conn)
        command.upgrade(config, "b4d7e2a9c815")
        _insert(conn, "collection_groups", id=1, name="Sagas", separator=1)
        _insert(conn, "collection_groups", id=2, name="Studios", separator=1)
        _insert(conn, "libraries", id="7", title="Movies")
        for collection_id, title, group_id, criteria in (
            (1, "SAGAS", 1, '{"conditions": [], "groups": [], "mode": "all"}'),
            (2, "Studios", 2, '{"conditions": [{"kind": "field"}], "mode": "all"}'),
        ):
            _insert(
                conn,
                "media_collections",
                id=collection_id,
                title=title,
                group_id=group_id,
            )
            _insert(conn, "collection_rules", collection_id=collection_id)
            conn.exec_driver_sql(
                "INSERT INTO collection_libraries (collection_id, library_id, "
                "media_type, criteria) VALUES (?, '7', 'movie', ?)",
                (collection_id, criteria),
            )

        command.upgrade(config, "e8a3c5d1f702")

        # A collection that selects titles is no separator, whatever its title.
        assert conn.exec_driver_sql(
            "SELECT id, kind FROM media_collections ORDER BY id"
        ).all() == [(1, "separator"), (2, "regular")]


def test_stored_runs_keep_only_the_figures_their_events_carry() -> None:
    job = {"kind": "audit", "status": "completed", "error": None}
    kept = {
        "run_id": "audit",
        "started_at": "2026-12-01T10:00:00Z",
        "finished_at": "2026-12-01T10:05:00Z",
        "done": 3,
        "total": 3,
        "log_outcomes": {"Mismatch": 1},
        "log_targets": {"Mismatch": 1},
    }
    retired = {
        "schedule": None,
        "results_found": 1,
        "issues_found": None,
        "log_total": 1,
        "total_folders": None,
        "scheduled": False,
        "filename": "overture.db",
        "stats": {"entries": 1},
    }
    finding = {"kind": "theme", "item_id": 1, "theme_id": "7"}
    issue = {"current_path": "/media/a.jpg", "theme_title": "kept"}
    with _at_revision("a9d4c6e1f837") as (conn, config):
        for kind, payload in (
            ("audit", finding | {"theme_title": "Main title"}),
            ("renamer", issue),
        ):
            conn.exec_driver_sql(
                "INSERT INTO job_runs (id, kind, started_at, event, summary, total, "
                "log_total, cleared) VALUES (?, ?, '2026-12-01', 'finished', ?, "
                "1, 1, 0)",
                (
                    kind,
                    kind,
                    json.dumps(
                        kept | retired | {"job": job | {"id": None, "target": None}}
                    ),
                ),
            )
            _insert(conn, "job_results", run_id=kind, payload=json.dumps(payload))
        conn.exec_driver_sql(
            "INSERT INTO catalog_items (media_type, tmdb_id, title, no_theme, "
            "catalog_synced_at) VALUES ('movie', 1, 'Alien', 0, '2026-12-01')"
        )
        conn.exec_driver_sql(
            "INSERT INTO catalog_collections (tmdb_id, title, no_theme, "
            "catalog_synced_at) VALUES (10, 'Saga', 0, '2026-12-01')"
        )

        def documents(statement: str) -> list[object]:
            return [
                json.loads(value)
                for value in conn.exec_driver_sql(statement).scalars().all()
            ]

        def catalog_rows() -> list[dict[str, object]]:
            return [
                dict(row)
                for statement in (
                    "SELECT * FROM catalog_items",
                    "SELECT * FROM catalog_collections",
                )
                for row in conn.exec_driver_sql(statement).mappings()
            ]

        command.upgrade(config, "b6e3f9a1d528")
        assert documents("SELECT summary FROM job_runs") == [kept | {"job": job}] * 2
        findings = "SELECT payload FROM job_results ORDER BY run_id"
        assert documents(findings) == [finding, issue]
        assert [row["title"] for row in catalog_rows()] == ["Alien", "Saga"]
        assert not any("catalog_synced_at" in row for row in catalog_rows())


def test_collections_and_groups_lose_their_dates() -> None:
    created = "2026-01-02 00:00:00.000000"
    with _at_revision("b6e3f9a1d528") as (conn, config):
        _insert(conn, "collection_groups", id=1, name="Sagas", generated_at=created)
        _insert(
            conn,
            "media_collections",
            id=1,
            title="Alien",
            kind="regular",
            order_type="release.asc",
            group_id=1,
            created_at=created,
            last_synced_at="2026-02-03 00:00:00.000000",
        )
        rows = "SELECT id, title, group_id, created_at FROM media_collections"

        command.upgrade(config, "c3f8b1d6e492")

        for table, column in (
            ("media_collections", "last_synced_at"),
            ("collection_groups", "generated_at"),
        ):
            assert column not in {
                each["name"] for each in inspect(conn).get_columns(table)
            }
        assert conn.exec_driver_sql(rows).all() == [(1, "Alien", 1, created)]


def test_the_download_queues_table_goes() -> None:
    with _at_revision("c3f8b1d6e492") as (conn, config):
        _insert(conn, "media_items", id=1, media_type="movie", title="Alien")
        _insert(
            conn,
            "download_jobs",
            id="queued",
            media_item_id=1,
            job_type="theme",
            status="pending",
            progress_percent=0,
            created_at="2026-01-02 00:00:00.000000",
        )

        command.upgrade(config, "d7a2e5c8f314")
        assert not inspect(conn).has_table("download_jobs")


def test_runs_and_notification_rules_name_no_download_kind() -> None:
    tables = ("job_runs", "notification_rules")

    def kinds(conn: Connection) -> list[bool]:
        inspector = inspect(conn)
        return [
            "'download'" in check["sqltext"]
            for table in tables
            for check in inspector.get_check_constraints(table)
            if check["name"] == f"ck_{table}_kind"
        ]

    with _at_revision("d7a2e5c8f314") as (conn, config):
        conn.exec_driver_sql(
            "INSERT INTO job_runs "
            "(id, kind, event, started_at, summary, total, log_total, cleared) "
            "VALUES ('run', 'sync', 'sync.completed', '2026-01-01 00:00:00', "
            "'{}', 0, 1, 0)"
        )
        _insert(conn, "job_log_lines", run_id="run", outcome="Added")
        _insert(conn, "notification_rules", kind="sync", failed=1, completed="never")
        assert kinds(conn) == [True, True]

        command.upgrade(config, "e4c9b7a1d635")
        assert kinds(conn) == [False, False]
        assert [
            len(conn.exec_driver_sql(query).all())
            for query in (
                "SELECT id FROM job_runs",
                "SELECT kind FROM notification_rules",
                "SELECT ordinal FROM job_log_lines",
            )
        ] == [1, 1, 1]


def test_a_run_says_its_kind_status_and_error_at_the_top_of_its_summary() -> None:
    def summary(kind: str, status: str, error: str | None) -> dict[str, Any]:
        said = None if error is None else {"message": error}
        job = {"kind": kind, "status": status, "error": said}
        return {"run_id": kind, "done": 2, "job": job}

    runs = (
        ("audit_fix", "audit.fix.failed", "failed", 'Plex said "no"'),
        ("sync", "sync.completed", "completed", None),
    )
    with _at_revision("e4c9b7a1d635") as (conn, config):
        for kind, event, status, error in runs:
            _insert(
                conn,
                "job_runs",
                id=kind,
                kind=kind,
                event=event,
                started_at="2026-01-01 00:00:00",
                summary=json.dumps(summary(kind, status, error)),
                total=0,
                log_total=1,
                cleared=0,
            )
            line = {"run_id": kind, "ordinal": 0, "outcome": "Added", "entry": "{}"}
            _insert(conn, "job_log_lines", **line)

        def stored(columns: str) -> list[tuple[Any, ...]]:
            rows = conn.exec_driver_sql(f"SELECT {columns} FROM job_runs ORDER BY id")  # ruff: ignore[suspicious-sql-string-construction] -- the test's own column names
            return [(*row[:-1], json.loads(row[-1])) for row in rows]

        command.upgrade(config, "f5a8c2d6b917")
        assert stored("id, summary") == [
            (
                kind,
                {
                    "run_id": kind,
                    "done": 2,
                    "kind": kind,
                    "status": status,
                    "error": error,
                },
            )
            for kind, _event, status, error in runs
        ]
        assert "event" not in {
            column["name"] for column in inspect(conn).get_columns("job_runs")
        }


@pytest.mark.parametrize(
    ("revision", "written"),
    [
        (
            "d55c703635bb",
            {
                "job": {"kind": "sync", "status": "completed"},
                "log_total": 1,
                "log_outcomes": {"Error": 1},
                "added": 1,
                "updated": 0,
                "errors": 1,
            },
        ),
        (
            "a9d4c6e1f837",
            {
                "job": {
                    "kind": "sync",
                    "status": "completed",
                    "id": None,
                    "target": None,
                    "error": None,
                },
                "read": None,
                "log_total": 1,
                "log_outcomes": {"Error": 1},
                "log_targets": {"Added": 1, "Error": 1},
                "log_servers": {},
            },
        ),
    ],
    ids=["v0.1.0", "v0.9.0"],
)
def test_the_run_a_release_stored_can_still_be_shown(
    revision: str, written: dict[str, object]
) -> None:
    at = "2026-01-01T00:00:00+00:00"
    log = {"outcome": "Error", "target": "Alien", "reason": "Not found", "at": at}
    facts = {"run_id": "a", "started_at": at, "finished_at": at, "done": 2, "total": 2}
    with _at_revision(revision) as (conn, config):
        _insert(
            conn,
            "job_runs",
            id="a",
            kind="sync",
            event="sync.completed",
            summary=json.dumps(written | facts | {"log": log, "schedule": "Nightly"}),
        )

        command.upgrade(config, "head")

        stored = conn.exec_driver_sql("SELECT summary FROM job_runs").scalar_one()
        shown = JobEvent.model_validate_json(stored)
    assert (shown.run_id, shown.status, shown.done) == ("a", "completed", 2)
    assert shown.log_targets == {"Added": 1, "Error": 1}


def test_an_assets_stored_status_goes() -> None:
    with _at_revision("f5a8c2d6b917") as (conn, config):
        _insert(conn, "media_items", id=1, media_type="movie")
        for term_id, kind in enumerate(("label", "genre"), 1):
            _insert(conn, "terms", id=term_id, kind=kind, name="Kept")
            _insert(
                conn, "media_item_terms", media_item_id=1, term_id=term_id, kind=kind
            )
        _insert(
            conn,
            "assets",
            id=1,
            media_item_id=1,
            kind="background",
            status="complete",
            needed=1,
            url="u",
        )

        command.upgrade(config, "a6d9e3b7c241")
        gone = {
            "assets": {"status"},
            "asset_deliveries": {"required", "checked_at"},
            "media_item_copies": {"verified_at"},
        }
        for table, columns in gone.items():
            left = {column["name"] for column in inspect(conn).get_columns(table)}
            assert not columns & left
        for table in ("terms", "media_item_terms"):
            kinds = conn.exec_driver_sql(f"SELECT kind FROM {table}").scalars()  # ruff: ignore[suspicious-sql-string-construction] -- the test's own table names
            assert kinds.all() == ["genre"]
        assert conn.exec_driver_sql("SELECT id, url FROM assets").all() == [(1, "u")]


def test_a_saved_preset_items_text_becomes_the_template_that_keeps_it() -> None:
    before = [
        {"title": "A", "sort_title": "~_A", "sort_title_format": None, "summary": None},
        {"title": "B", "summary": "In {December}"},
        {"title": "C", "summary": "Text", "summary_format": "{title}"},
        {"name": "Decades"},
    ]
    with _at_revision("a6d9e3b7c241") as (conn, config):
        for use_id, item in enumerate(before, 1):
            _insert(
                conn,
                "preset_uses",
                id=use_id,
                definition=json.dumps(item),
                group_id=use_id,
            )

        command.upgrade(config, "b9f4c6d2e853")

        stored = conn.exec_driver_sql("SELECT definition FROM preset_uses ORDER BY id")
        assert [json.loads(item) for item in stored.scalars()] == [
            {"title": "A", "sort_title_format": "~_A"},
            {"title": "B", "summary_format": "In {{December}}"},
            {"title": "C", "summary_format": "{title}"},
            {"name": "Decades"},
        ]


def test_a_catalog_row_becomes_the_entry_it_was_read_from() -> None:
    movie: Entry = {
        "media_type": "movie",
        "title": "Heat",
        "year": 1995,
        "tmdb_id": 949,
        "tvdb_id": None,
        "imdb_id": "tt0113277",
        "poster_url": "https://image.tmdb.org/t/p/original/heat.jpg",
        "background_url": None,
        "youtube_id_overturedb": None,
        "youtube_id_themerrdb": None,
        "no_theme": True,
    }
    show: Entry = {
        "media_type": "show",
        "title": "",
        "year": None,
        "tmdb_id": 1396,
        "tvdb_id": 81189,
        "imdb_id": None,
        "poster_url": None,
        "background_url": None,
        "youtube_id_overturedb": None,
        "youtube_id_themerrdb": "dQw4w9WgXcQ",
        "seasons": [
            {"season_num": 1, "poster_url": "https://image.tmdb.org/s1.jpg"},
            {"season_num": 2, "poster_url": "https://image.tmdb.org/s2.jpg"},
        ],
    }
    collection: Entry = {
        "media_type": "collection",
        "title": "Alien Collection",
        "tmdb_id": 8091,
        "poster_url_individual": None,
        "poster_url_matte": "https://image.tmdb.org/matte.jpg",
        "poster_url_overlay": None,
        "background_url": None,
        "youtube_id_overturedb": "abcdefghijk",
        "youtube_id_themerrdb": None,
    }

    with _at_revision("b9f4c6d2e853") as (conn, config):
        _insert(conn, "catalog_items", **{**movie, "id": 1})
        _insert(
            conn,
            "catalog_items",
            **{key: value for key, value in show.items() if key != "seasons"},
            id=2,
        )
        for number in (2, 1):
            _insert(
                conn,
                "catalog_item_seasons",
                id=3 - number,
                catalog_item_id=2,
                season_num=number,
                poster_url=f"https://image.tmdb.org/s{number}.jpg",
            )
        _insert(
            conn,
            "catalog_collections",
            **{key: value for key, value in collection.items() if key != "media_type"},
            id=1,
        )
        command.upgrade(config, "c1d7e5a3b946")

        stored = conn.exec_driver_sql(
            "SELECT media_type, tmdb_id, tvdb_id, imdb_id, entry "
            "FROM catalog_entries ORDER BY id"
        ).all()
        assert [json.loads(row.entry) for row in stored] == [movie, show, collection]
        assert [tuple(row)[:4] for row in stored] == [
            ("movie", 949, None, "tt0113277"),
            ("show", 1396, 81189, None),
            ("collection", 8091, None, None),
        ]


def test_indexes_another_covers_are_dropped() -> None:
    def indexes(conn: Connection) -> set[str | None]:
        inspector = inspect(conn)
        return {
            index["name"]
            for table in inspector.get_table_names()
            for index in inspector.get_indexes(table)
        }

    with _at_revision("c1d7e5a3b946") as (conn, config):
        before = indexes(conn)

        command.upgrade(config, "d2e8f6b4c057")

        assert before - indexes(conn) == {
            "ix_asset_deliveries_asset_id",
            "ix_assets_collection_id",
            "ix_assets_media_item_id",
            "ix_assets_season_id",
            "ix_collection_libraries_collection_id",
            "ix_media_items_media_type",
            "ix_saved_schedules_enabled",
            "ix_saved_schedules_kind",
            "ix_seasons_media_item_id",
        }
        plan = conn.exec_driver_sql(
            "EXPLAIN QUERY PLAN SELECT server_item_id FROM media_item_copies "
            "WHERE library_id = 'movies' AND media_item_id IN (1)"
        ).one()
        assert "ix_media_item_copies_media_item_id" in plan.detail


def _seed_collection_part(
    conn: Connection,
    collection_id: int,
    library_id: str,
    server_item_id: str | None,
    *,
    media_type: str = "movie",
    server_path: str | None = None,
    criteria: dict[str, object] | None = None,
) -> None:
    _insert(
        conn,
        "collection_libraries",
        collection_id=collection_id,
        library_id=library_id,
        media_type=media_type,
        server_id=int(library_id.split(":", maxsplit=1)[0]),
        server_item_id=server_item_id,
        server_path=server_path,
        criteria=json.dumps(criteria) if criteria else None,
    )


def test_what_each_server_has_of_a_collection_becomes_a_copy() -> None:
    films: dict[str, object] = {"match": "all", "conditions": ["films"]}
    shows: dict[str, object] = {"match": "all", "conditions": ["shows"]}
    with _at_revision("d2e8f6b4c057") as (conn, config):
        conn.exec_driver_sql("DELETE FROM media_servers")
        _insert(conn, "saved_filters", id=1, name="Horror", criteria="{}")
        for number, server_type in enumerate(("plex", "jellyfin"), 1):
            _insert(conn, "media_servers", id=number, server_type=server_type)
        for library_id, media_type in (
            ("1:1", "movie"),
            ("1:2", "show"),
            ("2:1", "movie"),
            ("2:2", "show"),
        ):
            _insert(
                conn,
                "libraries",
                id=library_id,
                server_id=int(library_id[0]),
                media_type=media_type,
            )
        for collection_id, title, values in (
            (
                1,
                "Synced",
                {
                    "kind": "smart",
                    "summary": "Sent",
                    "sort_title": "!Synced",
                    "collection_mode": "hide",
                    "collection_filtering": "user",
                    "visible_home": 1,
                },
            ),
            (2, "Edited", {"unsynced": 1, "unsynced_members": 1}),
            (3, "Failed", {"kind": "smart"}),
            (
                4,
                "Found",
                {
                    "kind": "smart",
                    "summary": "The server's",
                    "sort_title": "Found",
                },
            ),
            (5, "Repeated", {}),
            (6, "Claimed twice", {}),
        ):
            _insert(
                conn,
                "media_collections",
                id=collection_id,
                title=title,
                created_at="2026-01-01 00:00:00.000000",
                updated_at="2026-02-02 00:00:00.000000",
                **values,
            )
        for collection_id, values in (
            (1, {"smart": 1, "item_limit": 5}),
            (2, {}),
            (3, {"last_error": "Refused"}),
            (6, {}),
        ):
            _insert(conn, "collection_rules", collection_id=collection_id, **values)
        _seed_collection_part(conn, 1, "2:1", "box", criteria=films, server_path="/b")
        _seed_collection_part(conn, 1, "1:1", "101", criteria=films)
        _seed_collection_part(
            conn, 1, "2:2", "box", media_type="show", criteria=shows, server_path="/b"
        )
        _seed_collection_part(conn, 1, "1:2", None, media_type="show", criteria=shows)
        _seed_collection_part(conn, 2, "1:1", "102", criteria=films)
        _seed_collection_part(conn, 3, "1:1", "103", criteria=films)
        _seed_collection_part(conn, 4, "1:1", "104")
        # What another collection holds already.
        _seed_collection_part(conn, 5, "1:1", "101")
        _seed_collection_part(conn, 6, "1:1", "101", criteria=films)
        _insert(conn, "assets", id=1, collection_id=5, kind="poster")
        _insert(
            conn,
            "asset_deliveries",
            asset_id=1,
            server_id=1,
            server_item_id="101",
            channel="upload",
        )

        command.upgrade(config, "b8e4f2a7c930")

        rows = conn.exec_driver_sql(
            "SELECT id, summary, sort_title, members_chosen_at "
            "FROM media_collections ORDER BY id"
        ).all()
        # A managed one's text comes from its rule and templates.
        assert [tuple(row) for row in rows] == [
            (1, None, None, None),
            (2, None, None, "2026-02-02 00:00:00.000000"),
            (3, None, None, None),
            (4, "The server's", "Found", None),
            (6, None, None, None),
        ]
        copies = conn.exec_driver_sql(
            "SELECT c.*, group_concat(l.library_id) AS spans FROM collection_copies "
            "AS c JOIN (SELECT * FROM collection_libraries ORDER BY id) AS l "
            "ON l.copy_id = c.id GROUP BY c.id ORDER BY c.collection_id, spans"
        ).all()
        assert [
            (c.collection_id, c.spans, c.server_item_id, c.server_path, c.smart)
            for c in copies
        ] == [
            (1, "1:1", "101", None, 1),
            (1, "1:2", None, None, 0),
            (1, "2:1,2:2", "box", "/b", 0),
            (2, "1:1", "102", None, 0),
            (3, "1:1", "103", None, 1),
            (4, "1:1", "104", None, 1),
            (6, "1:1", None, None, 0),
        ]
        assert {c.members_sent_at for c in copies} == {None}
        plex, _, jellyfin, edited, failed, found, _ = (
            json.loads(c.applied or "null") for c in copies
        )
        assert plex == {
            "title": "Synced",
            "summary": "Sent",
            "sort_title": "!Synced",
            "order": "release.asc",
            "mode": "hide",
            "filtering": "user",
            "visibility": [True, False, False],
            "criteria": criteria_digest(
                CollectionCopy(
                    server_id=1,
                    libraries=[
                        CollectionLibrary(
                            library_id="1:1",
                            media_type=MediaType.MOVIE,
                            criteria=films,
                        )
                    ],
                ),
                limit=5,
                smart=True,
            ),
        }
        assert jellyfin["criteria"] == criteria_digest(
            CollectionCopy(
                server_id=2,
                libraries=[
                    CollectionLibrary(
                        library_id=library_id, media_type=media_type, criteria=criteria
                    )
                    for library_id, media_type, criteria in (
                        ("2:1", MediaType.MOVIE, films),
                        ("2:2", MediaType.SHOW, shows),
                    )
                ],
            ),
            limit=5,
            smart=False,
        )
        assert (edited, failed, found) == (None, {}, None)
        # A managed collection's kind follows its criteria, another's its server.
        kinds = conn.exec_driver_sql("SELECT id, kind FROM media_collections").all()
        assert dict(map(tuple, kinds)) == {
            1: "smart",
            2: "regular",
            3: "regular",
            4: "smart",
            6: "regular",
        }
        assert conn.exec_driver_sql("SELECT * FROM saved_filters").mappings().all() == [
            {"id": 1, "name": "Horror", "criteria": "{}", "media_type": None}
        ]
        assert conn.exec_driver_sql("SELECT count(*) FROM assets").scalar() == 0
        assert (
            conn.exec_driver_sql("SELECT count(*) FROM asset_deliveries").scalar() == 0
        )


def test_the_alembic_command_migrates_the_configured_database(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("OVERTURE_CONFIG_DIR", str(tmp_path))
    alembic_logger = logging.getLogger("alembic")
    monkeypatch.setattr(alembic_logger, "level", alembic_logger.level)
    first = min(
        ScriptDirectory.from_config(alembic_config()).walk_revisions(),
        key=lambda revision: revision.down_revision is not None,
    ).revision

    command.upgrade(alembic_config(), first)

    with sqlite3.connect(database_path(tmp_path)) as conn:
        assert conn.execute("SELECT version_num FROM alembic_version").fetchall() == [
            (first,)
        ]
    conn.close()
