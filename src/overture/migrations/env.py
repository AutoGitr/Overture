"""Alembic environment for the Overture SQLite database.

The URL comes from the application's configuration so that migrations always
target the same file the app opens, and SQLModel's
metadata drives autogenerate so a model change and its migration cannot
describe different schemas.
"""

lazy import logging

lazy from alembic import context
lazy from sqlalchemy import NullPool, create_engine
lazy from sqlalchemy.engine import Connection

lazy from overture.config import RuntimeSettings, load_configuration
lazy from overture.db import metadata
lazy from overture.runtime_paths import database_path


def _configure(connection: Connection) -> None:
    """Configure a live connection, including how autogenerate compares."""
    context.configure(
        connection=connection,
        target_metadata=metadata,
        # SQLite cannot ALTER most things in place; batch mode rewrites the
        # table instead, which is what makes column changes possible at all.
        render_as_batch=True,
        compare_type=True,
        compare_server_default=True,
        # The default comparisons, and CHECK constraints by name.
        autogenerate_plugins=[
            "alembic.autogenerate.*",
            "alembic.ext.checkconstraint_byname",
        ],
    )


def _run(connection: Connection) -> None:
    _configure(connection)
    with context.begin_transaction():
        context.run_migrations()


if (existing := context.config.attributes.get("connection")) is not None:
    # The app migrates on a connection it holds and owns logging.
    _run(existing)
else:
    # The standalone ``alembic`` command opens the configured database.
    logging.basicConfig(format="%(levelname)-5.5s [%(name)s] %(message)s")
    logging.getLogger("alembic").setLevel(logging.INFO)
    config_dir = load_configuration(RuntimeSettings).OVERTURE_CONFIG_DIR
    engine = create_engine(
        f"sqlite:///{database_path(config_dir).as_posix()}", poolclass=NullPool
    )
    with engine.connect() as opened:
        _run(opened)
