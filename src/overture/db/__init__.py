"""Database models and the schema they declare."""

# Loaded with the package, so that every model has registered its table.
from overture.db.tables import metadata

__all__ = ["metadata"]
