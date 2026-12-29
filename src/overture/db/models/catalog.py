"""Catalog models - curated external art and theme metadata."""

lazy from datetime import datetime
lazy from typing import Any, ClassVar

lazy from sqlmodel import JSON, Field, Index, SQLModel

lazy from overture.catalog_contract.contract import Entry
lazy from overture.db.columns import enum_type, typed_columns
lazy from overture.domain import CatalogMediaType


class StoredEntry(SQLModel, table=True):
    """An entry of the OvertureDB catalog, beside what it is looked up by."""

    __tablename__: ClassVar[Any] = "catalog_entries"
    __table_args__ = (
        Index("ix_catalog_entries_tmdb", "media_type", "tmdb_id"),
        Index("ix_catalog_entries_tvdb", "media_type", "tvdb_id"),
        Index("ix_catalog_entries_imdb", "media_type", "imdb_id"),
    )

    id: int | None = Field(default=None, primary_key=True)
    media_type: CatalogMediaType = Field(sa_type=enum_type(CatalogMediaType))
    tmdb_id: int | None = None
    tvdb_id: int | None = None
    imdb_id: str | None = None
    entry: Entry = Field(sa_type=JSON)


class CatalogDraft(SQLModel, table=True):
    """A local change to a catalog entry, waiting to be contributed.

    The draft holds the whole proposed entry and every identifier it has, so
    it still finds its catalog entry after that entry is renamed.
    """

    __tablename__: ClassVar[Any] = "catalog_drafts"

    id: int | None = Field(default=None, primary_key=True)
    media_type: CatalogMediaType = Field(
        sa_type=enum_type(CatalogMediaType), index=True
    )
    tmdb_id: int | None = Field(default=None, index=True)
    tvdb_id: int | None = Field(default=None, index=True)
    imdb_id: str | None = Field(default=None, index=True)
    entry: Entry = Field(sa_type=JSON)
    updated_at: datetime


typed_columns(StoredEntry)
typed_columns(CatalogDraft)
