"""How a title's stored rows read in the database record view."""

lazy from pydantic import Field

lazy from overture.schemas.base import StrictBaseModel
lazy from overture.schemas.catalog import CatalogEntry
lazy from overture.utils.types import JsonValue


class StoredRow(StrictBaseModel):
    """One row exactly as its table stores it."""

    table: str
    #: What the row holds, such as "Background" or "Season 2".
    title: str
    values: dict[str, JsonValue]


class DatabaseRecord(StrictBaseModel):
    """A record as stored, and what the API derives from it.

    ``stored`` is the record's own row first, then every row that refers to
    it through a foreign key, and theirs in turn. ``derived`` holds what the
    API shows that no column stores, so not the assets the asset rows hold.
    """

    stored: list[StoredRow]
    #: The metadata values a title holds, such as its genres, by kind.
    values: dict[str, list[str]] = Field(default_factory=dict[str, list[str]])
    derived: dict[str, JsonValue]
    #: The OvertureDB entry of the title or collection, if there is one.
    catalog: CatalogEntry | None = None
