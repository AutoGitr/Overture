"""What people do in Overture, done against disposable media servers.

Every check reads the server itself back, so what Overture believes and what
it answers are never the evidence.
"""

lazy from collections.abc import Awaitable, Callable
lazy from pathlib import Path
lazy from typing import Any

lazy from overture.domain import (
    ArtStyle,
    ArtType,
    CollectionOrder,
    CopyState,
    MediaType,
)
lazy from overture.media_servers.base import BaseMediaServerProvider
lazy from overture.utils.generated_art import render_art
lazy from scripts.verify.common import ApiError, Case, Steps, held_copies, named
lazy from scripts.verify.containers import until
lazy from scripts.verify.instance import OwnOverture
lazy from scripts.verify.media import LIBRARIES, RATINGS
lazy from scripts.verify.media_browser import MediaBrowserServer
lazy from scripts.verify.plex import PlexServer

type Direct = PlexServer | MediaBrowserServer

_VIDEO = "dQw4w9WgXcQ"
_GROUP = "Verify"


def _is(field: str, value: str) -> dict[str, Any]:
    return {"kind": "field", "field": field, "operator": "is", "value": value}


def _any_of(field: str, *values: str) -> dict[str, Any]:
    return {"mode": "any", "conditions": [_is(field, value) for value in values]}


class FlowCheck(Steps):
    """One pass through Overture with every server given running."""

    def __init__(
        self,
        overture: OwnOverture,
        servers: dict[str, tuple[Direct, BaseMediaServerProvider[Any]]],
        media: Path,
    ) -> None:
        super().__init__(" and ".join(servers), "flow")
        self.overture = overture
        self.servers = servers
        self.media = media
        #: Overture's numbers of the servers, by kind.
        self.numbers: dict[str, int] = {}
        #: Overture's libraries, by the name every server gives them.
        self.libraries: dict[str, list[str]] = {}

    async def run(self) -> list[Case]:
        """Make, change, sync and delete collections; return the cases."""
        if not await self.step("sync the libraries", self.first_sync):
            return self.cases
        rule = {
            "order_type": CollectionOrder.TITLE_ASC.value,
            "summary_format": "Made by the checks",
        }
        made = await self.step(
            "create a collection across libraries",
            lambda case: self.create(case, "The Verify Collection", "Action", **rule),
        )
        if made is not None:
            await self.step(
                "change its members, title and texts",
                lambda case: self.change(case, made),
            )
            await self.step(
                "hold every movie, sent in several requests",
                lambda case: self.everything(case, made),
            )
            await self.step(
                "send it a poster, a background and a theme",
                lambda case: self.collection_assets(case, made),
            )
            await self.step("write a title's poster and theme", self.title_assets)
            await self.step(
                "change nothing in a second sync", lambda case: self.quiet(case, made)
            )
            await self.step(
                "make a copy deleted on its server again",
                lambda case: self.remade(case, made),
            )
        if "plex" in self.servers:
            smart = await self.step(
                "create a smart collection",
                lambda case: self.create(
                    case, "Verify Smart", "Drama", smart=True, **rule
                ),
            )
            if smart is not None:
                await self.step(
                    "change the smart collection",
                    lambda case: self.change(case, smart, smart=True),
                )
                await self.step(
                    "change nothing in a second sync of it",
                    lambda case: self.quiet(case, smart),
                )
        if made is not None:
            await self.step(
                "delete the collection", lambda case: self.delete(case, made)
            )
        return self.cases

    async def first_sync(self, case: Case) -> bool:
        """Sync everything; whether Overture lists every title made for the servers."""
        # The checks depend on no outside service, OvertureDB included.
        await self.overture.change("PUT", "/api/catalog/enabled", {"enabled": False})
        self.numbers = {
            server["type"]: server["id"]
            for server in (await self.overture.get("/api/settings"))["media_servers"]
        }
        await self.sync(case)
        for media_type in MediaType:
            for library in await self.overture.get(
                "/api/library/libraries", media_type=media_type.value
            ):
                self.libraries.setdefault(library["title"], []).append(library["id"])
        items = (await self.overture.get("/api/library/items"))["items"]
        case.count = len(items)
        case.held = sum(len(library.titles) for library in LIBRARIES)
        return not case.problem

    async def sync(self, case: Case, **choice: Any) -> dict[str, Any]:
        """Sync, noting on *case* a run that failed or reports an error."""
        job = await self.overture.sync(**choice)
        if job["status"] != "completed" or job["log_outcomes"].get("Error"):
            page = await self.overture.get(
                f"/api/job-snapshots/log/{job['run_id']}", outcome="Error"
            )
            reasons = [f"{row['target']}: {row['reason']}" for row in page["items"]]
            case.error = f"the sync {job['status']}: {job['error'] or named(reasons)}"
        return job

    def rule(self, criteria: dict[str, Any], **settings: Any) -> dict[str, Any]:
        """A rule of the same criteria in every library."""
        return {
            "libraries": [
                {"library_id": library_id, "criteria": criteria}
                for ids in self.libraries.values()
                for library_id in ids
            ],
            **settings,
        }

    async def save(
        self, case: Case, title: str, rule: dict[str, Any], collection_id: int | None
    ) -> int:
        """Save a collection and sync it alone; return its ID."""
        body = {"title": title, "collection_group": _GROUP, "rule": rule}
        if collection_id is None:
            [added] = (
                await self.overture.change(
                    "POST",
                    "/api/collections",
                    {"items": [{"kind": "collection", **body}]},
                )
            )["items"]
            if added["error"] is not None:
                raise ApiError(f"{title} was not created: {added['error']}")
            saved_id: int = added["collection_id"]
        else:
            saved_id = collection_id
            await self.overture.change("PUT", f"/api/collections/{saved_id}", body)
        await self.sync(
            case, items=False, include_collections=False, collection_ids=[saved_id]
        )
        return saved_id

    async def copies(self, collection_id: int) -> list[tuple[str, str, list[str]]]:
        """Each server collection: its kind, ID and libraries' names."""
        row = await self.overture.get(f"/api/collections/{collection_id}")
        kinds = {number: kind for kind, number in self.numbers.items()}
        names = {key: name for name, ids in self.libraries.items() for key in ids}
        return [
            (
                kinds[copy["server_id"]],
                str(copy["server_item_id"]),
                [names[library] for library in copy["library_ids"]],
            )
            for copy in held_copies(row)
        ]

    async def shown(
        self, case: Case, collection_id: int, title: str, genre: str | None
    ) -> None:
        """Every server holds the collection with this title and these members.

        Without a *genre* it holds every title.
        """
        problems: list[str] = []
        copies = await self.copies(collection_id)
        if missing := set(self.servers) - {kind for kind, _, _ in copies}:
            problems.append(f"no copy on {named(missing)}")
        for kind, key, names in copies:
            direct, provider = self.servers[kind]
            expected = sum(
                len(library.titles) if genre is None else library.of_genre(genre)
                for library in LIBRARIES
                if library.name in names
            )
            held = await provider.collections.member_ids(key)
            if len(set(held)) != expected:
                problems.append(f"{kind} holds {len(set(held))}, not {expected}")
            if (fields := await direct.fields(key)).title != title:
                problems.append(f"{kind} names it {fields.title!r}")
        case.error = "; ".join(filter(None, [case.error, *problems]))

    async def create(self, case: Case, title: str, genre: str, **settings: Any) -> int:
        """Create a collection of one genre in every library."""
        rule = self.rule(_any_of("genre", genre), **settings)
        made = await self.save(case, title, rule, None)
        await self.shown(case, made, title, genre)
        return made

    async def change(
        self, case: Case, collection_id: int, *, smart: bool = False
    ) -> None:
        """Replace every member, the title, the order and the summary."""
        rule = self.rule(
            _any_of("genre", "Horror"),
            smart=smart,
            order_type=CollectionOrder.RELEASE_ASC.value,
            summary_format="Changed by the checks",
            sort_title_format="!{title}",
        )
        title = f"Changed {collection_id}"
        await self.save(case, title, rule, collection_id)
        await self.shown(case, collection_id, title, "Horror")
        for kind, key, _ in await self.copies(collection_id):
            held = await self.servers[kind][0].fields(key)
            wrong = held.against(title, f"!{title}", "Changed by the checks")
            case.error = "; ".join(filter(None, [case.error, *wrong]))

    async def everything(self, case: Case, collection_id: int) -> None:
        """Hold every title, more than one request adds."""
        rule = self.rule(
            _any_of("content_rating", *RATINGS),
            order_type=CollectionOrder.TITLE_ASC.value,
        )
        await self.save(case, "Everything", rule, collection_id)
        await self.shown(case, collection_id, "Everything", None)

    async def _upload(self, art_type: ArtType, text: str) -> tuple[str, bytes]:
        image = render_art(art_type, ArtStyle.DARK, text)
        kept = await self.overture.change("POST", "/api/art/uploads", image)
        return str(kept["upload_hash"]), image

    async def collection_assets(self, case: Case, collection_id: int) -> None:
        """Choose art and a theme, and find them on every server that keeps them."""
        path = f"/api/collections/{collection_id}"
        before = {
            key: await self.servers[kind][0].art(key)
            for kind, key, _ in await self.copies(collection_id)
        }
        for art_type in (ArtType.POSTER, ArtType.BACKGROUND):
            digest, _ = await self._upload(art_type, "Collection")
            await self.overture.change(
                "PUT", f"{path}/art/{art_type.value}", {"upload_hash": digest}
            )
        if themed := set(self.servers) - {"emby"}:
            await self.overture.change("PUT", f"{path}/theme", {"youtube_id": _VIDEO})
        await self.overture.downloads_done()
        await self.sync(
            case, items=False, include_collections=False, collection_ids=[collection_id]
        )
        problems: list[str] = []
        for kind, key, _ in await self.copies(collection_id):
            direct, _ = self.servers[kind]
            problems += [
                f"{kind} shows no new {name}"
                for name, old, new in zip(
                    ("poster", "background"),
                    before[key],
                    await direct.art(key),
                    strict=True,
                )
                if not new or new == old
            ]
            if kind in themed and not await direct.has_theme(key):
                problems.append(f"{kind} plays no theme")
        assets = (await self.overture.get(path))["assets"]
        problems += self._undelivered(assets, ["poster", "background"])
        if themed:
            problems += self._undelivered(assets, ["theme"])
        case.error = "; ".join(filter(None, [case.error, *problems]))

    @staticmethod
    def _undelivered(assets: dict[str, Any], names: list[str]) -> list[str]:
        """The assets Overture itself says are not where they belong."""
        return [
            f"Overture calls the {name} {assets[name]['status']}"
            for name in names
            if assets[name]["status"] != "complete"
        ]

    async def title_assets(self, case: Case) -> None:
        """Choose a movie's poster and theme, and find them in its folder."""
        library = LIBRARIES[0]
        ids = self.libraries[library.name]
        items = await self.overture.get("/api/library/items", media_type="movie")
        item = next(row for row in items["items"] if set(row["library_ids"]) & set(ids))
        path = f"/api/library/items/{item['id']}"
        digest, image = await self._upload(ArtType.POSTER, "Title")
        await self.overture.change("PUT", f"{path}/art/poster", {"upload_hash": digest})
        await self.overture.change("PUT", f"{path}/theme", {"youtube_id": _VIDEO})
        await self.overture.downloads_done()
        saved = await self.overture.get(path)
        problems = self._undelivered(saved["assets"], ["poster", "theme"])
        posters = [
            file
            for file in (self.media / library.name).glob("*/poster.*")
            if file.read_bytes() == image
        ]
        if len(posters) != 1:
            problems.append(f"{len(posters)} movie folders hold the poster")
        elif not (posters[0].parent / "theme.mp3").is_file():
            problems.append("its folder holds no theme.mp3")
        case.error = "; ".join(problems)
        for kind, (direct, _) in self.servers.items():
            # Whether Plex reads a poster from a folder is a library's setting.
            if kind == "plex":
                continue
            for copy in held_copies(saved):
                if copy["server_id"] == self.numbers[kind]:
                    await self._shows_poster(direct, str(copy["server_item_id"]))

    @staticmethod
    async def _shows_poster(direct: Direct, key: str) -> None:
        """Wait for the server to read a title's new poster, as Overture asked."""

        async def shown() -> object:
            return (await direct.art(key))[0]

        await until(f"{direct.server} to show the poster of {key}", shown)

    async def quiet(self, case: Case, collection_id: int) -> None:
        """Sync twice more: the second sync finds and changes nothing."""
        await self.sync(case)
        before = await self._everywhere(collection_id)
        job = await self.sync(case)
        changed = {
            outcome: count
            for outcome, count in job["log_outcomes"].items()
            if outcome not in {"Started", "Checked", "Unchanged"}
        }
        if changed:
            page = await self.overture.get(
                f"/api/job-snapshots/log/{job['run_id']}", outcome=list(changed)
            )
            reasons = [f"{row['target']}: {row['reason']}" for row in page["items"]]
            case.error = f"the second sync reports {changed}: {named(reasons)}"
        elif (after := await self._everywhere(collection_id)) != before:
            case.error = f"what the servers show changed from {before} to {after}"

    async def _everywhere(self, collection_id: int) -> dict[str, tuple[object, ...]]:
        """What each server shows of the collection, by its copy's ID."""
        shown: dict[str, tuple[object, ...]] = {}
        for kind, key, _ in await self.copies(collection_id):
            direct, provider = self.servers[kind]
            members = await provider.collections.member_ids(key)
            shown[key] = (await direct.fields(key), await direct.art(key), members)
        return shown

    async def remade(self, case: Case, collection_id: int) -> None:
        """Delete each copy on its own server; a sync makes it again."""
        for kind, key, _ in await self.copies(collection_id):
            direct, provider = self.servers[kind]
            await direct.settled(key)
            await provider.collections.delete(key)
        await self.sync(case)
        await self.shown(case, collection_id, "Everything", None)

    async def delete(self, case: Case, collection_id: int) -> None:
        """Delete the collection in Overture and on every server."""
        copies = await self.copies(collection_id)
        for kind, key, _ in copies:
            await self.servers[kind][0].settled(key)
        await self.overture.change("DELETE", f"/api/collections/{collection_id}")
        left = [
            kind
            for kind, key, _ in copies
            if await self.servers[kind][1].collections.exists(key)
        ]
        if left:
            case.error = f"{named(left)} still holds it"

    async def outage(
        self,
        kind: str,
        stop: Callable[[], None],
        start: Callable[[], Awaitable[None]],
    ) -> list[Case]:
        """Change a collection while server *kind* is down, then bring it back."""
        self.cases = []
        rule = {"order_type": CollectionOrder.TITLE_ASC.value}
        made = await self.step(
            f"create a collection before {kind} stops",
            lambda case: self.create(case, "Outage", "Comedy", **rule),
        )
        if made is None:
            return self.cases
        stop()
        await self.step(
            f"change it on the others while {kind} is down",
            lambda case: self.without(case, made, kind),
        )
        await start()
        await self.step(
            f"bring {kind} up to date once it is back",
            lambda case: self.caught_up(case, made),
        )
        await self.step("delete the collection", lambda case: self.delete(case, made))
        return self.cases

    async def without(self, case: Case, collection_id: int, down: str) -> None:
        """Save a change with *down* away: the others get it, and *down* is named."""
        body = {
            "title": "Outage changed",
            "collection_group": _GROUP,
            "rule": self.rule(
                _any_of("genre", "Romance"), order_type=CollectionOrder.TITLE_ASC.value
            ),
        }
        await self.overture.change("PUT", f"/api/collections/{collection_id}", body)
        await self.overture.sync(
            items=False, include_collections=False, collection_ids=[collection_id]
        )
        problems: list[str] = []
        for kind, key, names in await self.copies(collection_id):
            if kind == down:
                continue
            direct, provider = self.servers[kind]
            expected = sum(
                library.of_genre("Romance")
                for library in LIBRARIES
                if library.name in names
            )
            held = await provider.collections.member_ids(key)
            if len(held) != expected:
                problems.append(f"{kind} holds {len(held)}, not {expected}")
            if (fields := await direct.fields(key)).title != body["title"]:
                problems.append(f"{kind} names it {fields.title!r}")
        behind = await self.behind(collection_id)
        if behind != {down}:
            problems.append(f"Overture says {sorted(behind)} is behind, not {down}")
        case.error = "; ".join(problems)

    async def caught_up(self, case: Case, collection_id: int) -> None:
        """A sync sends the returned server what it missed, and says so."""
        await self.sync(case)
        await self.shown(case, collection_id, "Outage changed", "Romance")
        if behind := await self.behind(collection_id):
            case.error = case.error or f"Overture still says {sorted(behind)} is behind"

    async def behind(self, collection_id: int) -> set[str]:
        """The servers Overture does not say are synced."""
        row = await self.overture.get(f"/api/collections/{collection_id}")
        return {
            kind
            for kind, number in self.numbers.items()
            for copy in row["copies"]
            if copy["server_id"] == number and copy["state"] != CopyState.SYNCED
        }
