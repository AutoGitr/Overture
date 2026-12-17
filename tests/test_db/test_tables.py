"""Every SQLModel table is discovered and describes its rows."""

lazy import pytest
lazy from sqlmodel import SQLModel

lazy from overture.db import columns
lazy from overture.db.models.media_item import MediaItem
lazy from overture.db.tables import table_description, table_models, table_of


def test_every_table_is_found_and_says_what_its_rows_are() -> None:
    models = table_models()

    assert {table_of(model).name for model in models} == set(SQLModel.metadata.tables)
    assert [model.__name__ for model in models if not table_description(model)] == []


def test_only_a_model_of_a_table_gets_typed_columns(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Mapper:
        local_table = "a join"

    def inspect(_model: object) -> Mapper:
        return Mapper()

    monkeypatch.setattr(columns, "inspect", inspect)
    with pytest.raises(TypeError, match="MediaItem is not mapped to a table"):
        columns.typed_columns(MediaItem)
