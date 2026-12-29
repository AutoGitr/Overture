"""The database record view of a title: its stored rows, named, and what it adds."""

lazy from collections.abc import Mapping, Sequence

lazy from pydantic import BaseModel

lazy from overture.catalog_contract.contract import Entry
lazy from overture.db.models.asset import Asset, AssetDelivery
lazy from overture.db.models.media_collection import CollectionCopy, CollectionLibrary
lazy from overture.db.models.media_item_copy import MediaItemCopy
lazy from overture.db.models.season import Season
lazy from overture.domain import TermKind
lazy from overture.schemas.catalog import CatalogEntry
lazy from overture.schemas.records import DatabaseRecord, StoredRow
lazy from overture.utils.types import JsonValue


def database_record(
    rows: Sequence[tuple[str, dict[str, JsonValue]]],
    read: BaseModel,
    values: Mapping[TermKind, list[str]] | None = None,
    *,
    libraries: Mapping[str, str],
    servers: Mapping[int, str],
    catalog: Entry | None = None,
) -> DatabaseRecord:
    """The stored rows, and what *read* shows beyond the record's own columns.

    *libraries* and *servers* name the libraries and media servers the
    rows are about, by their IDs.
    """
    season_nums = {
        values["id"]: values["season_num"]
        for table, values in rows
        if table == Season.__tablename__
    }
    assets: dict[JsonValue, str] = {}
    stored: list[StoredRow] = []
    for table, row in rows:
        title = _title(
            table,
            row,
            season_nums=season_nums,
            assets=assets,
            libraries=libraries,
            servers=servers,
        )
        if table == Asset.__tablename__:
            assets[row["id"]] = title
        stored.append(StoredRow(table=table, title=title, values=row))
    shown = set(stored[0].values) if stored else set[str]()
    if any(row.table == Asset.__tablename__ for row in stored):
        shown.add("assets")
    return DatabaseRecord(
        stored=stored,
        values={str(kind): names for kind, names in (values or {}).items()},
        derived={
            key: value
            for key, value in read.model_dump(mode="json").items()
            if key not in shown
        },
        catalog=None if catalog is None else CatalogEntry.model_validate(catalog),
    )


def _title(
    table: str,
    values: dict[str, JsonValue],
    *,
    season_nums: Mapping[JsonValue, JsonValue],
    assets: Mapping[JsonValue, str],
    libraries: Mapping[str, str],
    servers: Mapping[int, str],
) -> str:
    """Name a stored row by what it holds, or by its table and key.

    *assets* names the asset rows read so far, which precede their deliveries.
    """
    if table in {MediaItemCopy.__tablename__, CollectionLibrary.__tablename__}:
        library = str(values["library_id"])
        place = "Copy in" if table == MediaItemCopy.__tablename__ else "Members in"
        return f"{place} {libraries.get(library, library)}"
    if table == CollectionCopy.__tablename__:
        return f"Copy on {_server(values['server_id'], servers)}"
    if table == Season.__tablename__:
        return f"Season {values['season_num']}"
    if table == Asset.__tablename__:
        label = str(values["kind"]).replace("_", " ").capitalize()
        season = season_nums.get(values["season_id"])
        return label if season is None else f"Season {season} poster"
    if table == AssetDelivery.__tablename__:
        asset = assets.get(values["asset_id"], "Asset")
        if values["server_id"] is None:
            return f"{asset} file in the media folder"
        return f"{asset} on {_server(values['server_id'], servers)}"
    words = table.removesuffix("s").replace("_", " ").capitalize()
    key = values.get("id")
    return words if key is None else f"{words} {key}"


def _server(server_id: JsonValue, servers: Mapping[int, str]) -> str:
    """The name of a server a row refers to, or its number."""
    return next(
        (title for number, title in servers.items() if number == server_id),
        f"server {server_id}",
    )
