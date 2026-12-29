"""The checks of one library in Overture and on its server."""

lazy from collections.abc import Awaitable, Callable
lazy from typing import Any, Protocol

lazy import httpx2

lazy from overture.domain import CopyState
lazy from overture.schemas.collections import CollectionRuleWrite
lazy from scripts.verify.common import (
    ORDER_DEPTH,
    ApiError,
    Case,
    Listing,
    Overture,
    ServerArt,
    collection_copy,
    failure,
    field_value,
    held_copies,
    holds_server_theme,
    single,
)


class DirectCheck(Protocol):
    """A server asked directly, which checks a library against its own API."""

    server: str

    async def check_library(self, library: Library) -> None:
        """Check *library* on the server."""
        ...


#: Conditions Plex answers by rules of its own, which no evaluator can share.
PLEX_DIFFERS: dict[tuple[str, str], str] = {
    ("title", "contains"): (
        "Plex's title contains matches words starting with the text, in the "
        "title and original title, while its does not contain matches any part"
    ),
    ("plays", "is_not"): (
        "Plex keeps no play count for titles never played, rated or resumed, "
        "so is not leaves them out"
    ),
}


#: Fields whose regular evaluation reads play state as of the last library sync.
PLAY_STATE = frozenset({"in_progress", "unplayed", "plays", "last_played"})


class Library:
    """The checks of one library in Overture, and on its server."""

    def __init__(
        self,
        overture: Overture,
        server: str,
        *,
        capabilities: dict[str, Any],
        media_type: str,
        library: dict[str, Any],
        regular: set[str],
        items: list[dict[str, Any]],
        collections: list[dict[str, Any]],
        direct: DirectCheck | None,
        listing: Listing,
        lead: bool,
    ) -> None:
        self.overture = overture
        self.server = server
        self.capabilities = capabilities
        self.media_type = media_type
        self.id: str = library["id"]
        #: The server's own key of the library, which its API takes.
        self.key: str = library["id"].partition(":")[2]
        self.name = f"{library['title']} ({media_type})"
        self.plex_smart = "plex" in capabilities["server_types"]
        self.fields = {entry["field"]: entry for entry in capabilities["fields"]}
        #: Regular collections' titles: Plex tests membership of these only.
        self.regular = regular
        self.items = items
        self.collections = collections
        self.direct = direct
        self.listing = listing
        #: Its server leads, so it gives the details of the titles it holds.
        self.lead = lead
        #: The members the server counts in each of its collections, by its ID.
        self.held: dict[str, int] = {}
        #: What the server shows of each of its collections, by its ID.
        self.shown: dict[str, ServerArt] = {}
        self._values: dict[str, list[dict[str, Any]] | ApiError] = {}
        self.cases: list[Case] = []

    def case(self, check: str, label: str) -> Case:
        """Start a case of *check* in this library, labelled *label*."""
        case = Case(self.server, self.name, check, label)
        self.cases.append(case)
        return case

    async def values(self, field_name: str) -> list[dict[str, Any]]:
        """The values the editor offers for a field, fetched once."""
        if field_name not in self._values:
            try:
                self._values[field_name] = await self.overture.get(
                    "/api/collections/field-values",
                    media_type=self.media_type,
                    library_id=self.id,
                    field=field_name,
                )
            except ApiError as exc:
                self._values[field_name] = exc
        found = self._values[field_name]
        if isinstance(found, ApiError):
            raise found
        return found

    def record(self, case: Case, rule: dict[str, Any], count: int) -> None:
        """Note a count as Plex's when Plex evaluates the rule, else as Overture's."""
        if rule.get("smart") and self.plex_smart:
            case.smart_count = count
        else:
            case.count = count

    async def preview(self, case: Case, rule: dict[str, Any]) -> list[str]:
        """Record what a rule of this library previews to; return its members."""
        try:
            result = (await self.overture.preview(rule))[0]
        except ApiError as exc:
            case.error = str(exc)
            return []
        self.record(case, rule, result["member_count"])
        members: list[str] = result["members"]
        case.members = members[:ORDER_DEPTH]
        return members

    async def check(self) -> list[Case]:
        """Run every check of the library; one that fails leaves the others to run."""
        stages: list[tuple[str, Callable[[], Awaitable[None]]]] = [
            ("fields", self.check_fields),
        ]
        if (direct := self.direct) is not None:
            stages.append((direct.server, lambda: direct.check_library(self)))
        for name, stage in stages:
            try:
                await stage()
            except (ApiError, httpx2.HTTPError) as exc:
                self.case("stage", name).error = failure(exc)
        return self.cases

    async def check_fields(self) -> None:
        """Preview every field and operator, by both evaluators where both can."""
        for entry in self.fields.values():
            values: list[dict[str, Any]] = []
            if entry["kind"] in {"tag", "text"}:
                case = self.case("values", entry["label"])
                try:
                    values = await self.values(entry["field"])
                except ApiError as exc:
                    case.error = str(exc)
                    continue
                case.note = f"{len(values)} values"
            if entry["field"] == "collection" and self.plex_smart and entry["smart"]:
                values = [row for row in values if row["value"] in self.regular]
            local: list[str] = entry["operators"] if entry["local"] else []
            smart: list[str] = entry["smart_operators"] if self.plex_smart else []
            for operator in dict.fromkeys([*local, *smart]):
                value = field_value(entry["kind"], operator, values)
                label = f"{entry['label']} {operator} {value!r}"
                case = self.case("field", label)
                if value is None:
                    case.note = "no value in the library to test"
                    continue
                condition = {
                    "kind": "field",
                    "field": entry["field"],
                    "operator": operator,
                    "value": value,
                }
                if operator in local and operator in smart:
                    await self.compare(entry, condition, case)
                else:
                    await self.preview(
                        case, single(self.id, condition, smart=operator in smart)
                    )

    async def compare(
        self, entry: dict[str, Any], condition: dict[str, Any], case: Case
    ) -> None:
        """Preview by both evaluators, which must select as many titles."""
        case.differs = PLEX_DIFFERS.get((entry["field"], condition["operator"]), "")
        for smart in (False, True):
            await self.preview(case, single(self.id, condition, smart=smart))
        if not case.mismatch:
            return
        if entry["field"] in PLAY_STATE:
            # A regular collection reads play state as of the last sync, by
            # design, so the two differ until the next one.
            case.differs = (
                "Overture reads play state as of the last library sync; "
                "sync and run again"
            )
        case.note = case.differs

    async def check_collection(self, collection: dict[str, Any]) -> None:
        """Preview a managed collection's rule against what its copy here holds.

        Each server collection is compared on its own: the collection's count
        is of its members on every server, which one server's copy need not
        hold.
        """
        case = self.case("collection", f"{collection['title']} ({collection['kind']})")
        copy = collection_copy(collection, self.id)
        if copy is None or copy["state"] == CopyState.BEHIND:
            case.note = "not on the server as Overture says"
            return
        try:
            saved = (
                await self.overture.get(
                    f"/api/collections/{collection['id']}", media_type=self.media_type
                )
            )["rule"]
        except ApiError as exc:
            case.error = str(exc)
            return
        if saved["last_error"]:
            self.case("last sync", collection["title"]).error = saved["last_error"]
        server_id = str(copy["server_item_id"])
        self.check_assets(collection, server_id)
        rule = {
            key: value
            for key, value in saved.items()
            if key in CollectionRuleWrite.model_fields
        }
        parts = [
            part
            for part in rule["libraries"]
            if part["library_id"] in copy["library_ids"]
        ]
        if not parts:
            case.error = "its rule holds no criteria for this library"
            return
        try:
            found = await self.overture.preview(
                {**rule, "libraries": parts}, collection["id"]
            )
        except ApiError as exc:
            case.error = str(exc)
            return
        self.record(case, rule, sum(row["member_count"] for row in found))
        case.members = found[0]["members"][:ORDER_DEPTH]
        if collection["below_minimum"]:
            return
        case.held = self.held.get(
            server_id,
            collection["child_count"] if len(held_copies(collection)) == 1 else None,
        )

    def check_assets(self, collection: dict[str, Any], server_id: str) -> None:
        """Overture holds what it chose as sent, and the server shows it.

        A choice whose status is not complete is one Overture no longer
        records as on the server, such as one a sync forgot.
        """
        case = self.case("assets", collection["title"])
        problems: list[str] = []
        notes: list[str] = []
        shown = self.shown.get(server_id)
        for art in ("poster", "background"):
            asset = collection["assets"][art]
            if not asset["needed"] or not asset["selected"]:
                continue
            if asset["status"] != "complete":
                problems.append(
                    f"Overture chose a {art} but holds no record of sending it"
                )
            elif shown is not None and not getattr(shown, art):
                problems.append(f"the server shows no {art} Overture sent")
        copy = collection_copy(collection, self.id)
        theme_asset = collection["assets"]["theme"]
        theme = bool(
            theme_asset["selected"]
            or holds_server_theme(collection, copy["server_id"] if copy else None)
        )
        if shown is not None and shown.theme is not None:
            if theme and not shown.theme:
                problems.append("the server holds none of the theme Overture holds")
            elif shown.theme and not theme:
                notes.append("the server holds a theme Overture does not know")
        case.error = "; ".join(problems)
        case.note = "; ".join(notes)

    def offered_values(self, field_name: str) -> set[str]:
        """The values already fetched for a field, folded."""
        found = self._values.get(field_name)
        return (
            set()
            if found is None or isinstance(found, ApiError)
            else {str(row["value"]).casefold() for row in found}
        )
