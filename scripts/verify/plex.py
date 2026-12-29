"""Plex, read directly, as the checks compare Overture with it."""

lazy from typing import Any

lazy from scripts.verify.common import (
    HeldFields,
    Server,
    ServerArt,
    collection_copy,
    collection_inventory,
    held_copies,
    holds_server_theme,
    inventory,
    item_copy_id,
)
lazy from scripts.verify.library import Library

#: Plex's page size when listing a section's items.
PLEX_PAGE = 500


PLEX_TYPES = {"movie": 1, "show": 2}


class PlexServer(Server):
    """Plex, asked directly with its token."""

    server = "plex"

    def __init__(self, base_url: str, token: str, *, verify: bool = True) -> None:
        super().__init__(base_url, {"X-Plex-Token": token}, verify=verify)
        self._directories: dict[tuple[str, int | None], dict[str, str]] = {}

    async def container(self, path: str, **params: Any) -> dict[str, Any]:
        """Return the ``MediaContainer`` of Plex's answer to *path*."""
        return (await self.get(path, **params))["MediaContainer"]

    async def held(self, item_id: str) -> dict[str, Any]:
        """One item or collection with every field."""
        [row] = (await self.container(f"/library/metadata/{item_id}")).get(
            "Metadata", [{}]
        )
        return row

    async def art(self, item_id: str) -> tuple[Any, Any]:
        """What Plex names the item's poster and background by."""
        row = await self.held(item_id)
        return row.get("thumb"), row.get("art")

    async def has_theme(self, collection_id: str) -> bool:
        """Whether Plex plays a theme for the collection."""
        return bool((await self.held(collection_id)).get("theme"))

    async def settled(self, item_id: str) -> None:
        """Plex has saved an edit once it answers it."""

    async def fields(self, collection_id: str) -> HeldFields:
        """The collection's title, sort title and summary, and which Plex locks."""
        row = await self.held(collection_id)
        names = {"title": "title", "titleSort": "sort title", "summary": "summary"}
        title = str(row.get("title") or "")
        return HeldFields(
            title=title,
            # Plex leaves out a sort title that is the title itself.
            sort_title=str(row.get("titleSort") or title),
            summary=str(row.get("summary") or ""),
            locked=frozenset(
                names[field["name"]]
                for field in row.get("Field", [])
                if field.get("locked") and field.get("name") in names
            ),
        )

    async def rows(self, path: str, **params: str | int) -> list[dict[str, Any]]:
        """Return every page of one of Plex's listings."""
        rows: list[dict[str, Any]] = []
        while True:
            page = await self.container(
                path,
                **params,
                **{
                    "X-Plex-Container-Start": len(rows),
                    "X-Plex-Container-Size": PLEX_PAGE,
                },
            )
            found = page.get("Metadata", [])
            rows += found
            if len(found) < PLEX_PAGE:
                return rows

    async def libraries(self, media_type: str) -> dict[str, str]:
        """Return Plex's libraries of *media_type*, titled by key."""
        sections = (await self.container("/library/sections")).get("Directory", [])
        return {
            str(row["key"]): row["title"]
            for row in sections
            if row["type"] == media_type
        }

    async def item_ids(self, library_id: str, media_type: str) -> set[str]:
        """Return the IDs of Plex's items of *media_type* in a library."""
        rows = await self.rows(
            f"/library/sections/{library_id}/all", type=PLEX_TYPES[media_type]
        )
        return {str(row["ratingKey"]) for row in rows}

    async def collections(self, library_id: str) -> dict[str, dict[str, Any]]:
        """Return Plex's collections in a library, by key."""
        rows = await self.rows(
            f"/library/sections/{library_id}/collections", includeFields="theme"
        )
        return {str(row["ratingKey"]): row for row in rows}

    async def check_library(self, library: Library) -> None:
        """Compare the library's items with those Plex holds."""
        held = await self.item_ids(library.key, library.media_type)
        inventory(
            library.case("inventory", "items"),
            {item_copy_id(item, library.id) for item in library.items},
            held,
            noun="items",
        )
        listed = await self.collections(library.key)
        mine = {
            str(copy["server_item_id"]): row
            for row in library.collections
            if (copy := collection_copy(row, library.id))
        }
        collection_inventory(
            library.case("inventory", "collections"),
            library.listing,
            library.media_type,
            mine,
            {
                key: (row["title"], int(row.get("childCount", 0)), row.get("subtype"))
                for key, row in listed.items()
            },
        )
        for key, row in listed.items():
            if (ours := mine.get(key)) is None:
                continue
            library.held[key] = int(row.get("childCount", 0))
            thumb = str(row.get("thumb") or "")
            # Plex composes a poster from the members of a collection without one.
            library.shown[key] = ServerArt(
                poster=bool(thumb) and "/composite/" not in thumb,
                background=bool(row.get("art")),
                theme=bool(row.get("theme")),
            )
            case = library.case("inventory", f"{row['title']} members")
            case.held = library.held[key]
            # Overture counts the members on every server holding a copy.
            if len(held_copies(ours)) == 1:
                case.count = ours["child_count"]
            else:
                case.note = (
                    f"Overture counts its members on {len(ours['copies'])} servers"
                )
            problems: list[str] = []
            if bool(int(row.get("smart", 0))) != (ours["kind"] == "smart"):
                problems.append(
                    f"Plex says smart={row.get('smart')}, Overture {ours['kind']}"
                )
            if row["title"] != ours["title"]:
                problems.append(f"Plex names it {row['title']!r}")
            ours_copy = collection_copy(ours, library.id)
            has_theme = holds_server_theme(
                ours, ours_copy["server_id"] if ours_copy else None
            )
            if bool(row.get("theme")) != has_theme:
                problems.append(
                    "Plex holds a theme Overture does not know"
                    if row.get("theme")
                    else "Overture lists a theme Plex does not hold"
                )
            case.error = "; ".join(problems)
