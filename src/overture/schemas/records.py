"""Database record REST schemas."""

lazy from collections.abc import Mapping, Sequence

lazy from pydantic import BaseModel, Field

lazy from overture.db.models.asset import Asset, AssetDelivery
lazy from overture.db.models.media_collection import CollectionLibrary
lazy from overture.db.models.media_item_copy import MediaItemCopy
lazy from overture.db.models.season import Season
lazy from overture.domain import TermKind
lazy from overture.schemas.base import StrictBaseModel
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

    @classmethod
    def of(
        cls,
        rows: Sequence[tuple[str, dict[str, JsonValue]]],
        read: BaseModel,
        values: Mapping[TermKind, list[str]] | None = None,
        *,
        libraries: Mapping[str, str],
        servers: Mapping[int, str],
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
        return cls(
            stored=stored,
            values={str(kind): names for kind, names in (values or {}).items()},
            derived={
                key: value
                for key, value in read.model_dump(mode="json").items()
                if key not in shown
            },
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
        return f"Copy in {libraries.get(library, library)}"
    if table == Season.__tablename__:
        return f"Season {values['season_num']}"
    if table == Asset.__tablename__:
        label = str(values["kind"]).replace("_", " ").capitalize()
        season = season_nums.get(values["season_id"])
        return label if season is None else f"Season {season} poster"
    if table == AssetDelivery.__tablename__:
        asset = assets.get(values["asset_id"], "Asset")
        server = values["server_id"]
        if not isinstance(server, int):
            return f"{asset} file in the media folder"
        return f"{asset} on {servers.get(server, f'server {server}')}"
    words = table.removesuffix("s").replace("_", " ").capitalize()
    key = values.get("id")
    return words if key is None else f"{words} {key}"
