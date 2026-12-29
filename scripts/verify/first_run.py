"""Each media server's first run: an administrator, a key and scanned libraries."""

lazy from collections.abc import Callable, Mapping
lazy from typing import Any

lazy import httpx2

lazy from overture.domain import MediaType
lazy from scripts.verify.containers import until
lazy from scripts.verify.media import (
    GENRES,
    LIBRARIES,
    RATINGS,
    TAGS,
    MediaLibrary,
    Title,
)
lazy from scripts.verify.plex import PLEX_PAGE, PLEX_TYPES

_USER = "verify"
_PASSWORD = "verify-only"  # ruff: ignore[hardcoded-password-string] -- of a server that lives for one run
#: Overture requires a token; ``plex-door`` drops it before Plex sees it.
_NO_ACCOUNT = "no-account"
_APP = "Overture verify"
#: How a client names itself to Jellyfin and Emby when it signs in.
_CLIENT = (
    f'MediaBrowser Client="{_APP}", Device="{_APP}", DeviceId="verify", Version="1"'
)
_SCAN = "RefreshLibrary"
_KINDS = {
    MediaType.MOVIE: ("movies", ("Movie",)),
    MediaType.SHOW: ("tvshows", ("Series", "Season", "Episode")),
}
_PLEX_SCANNERS = {
    MediaType.MOVIE: "Plex Movie",
    MediaType.SHOW: "Plex TV Series",
}


async def _answers(client: httpx2.AsyncClient, path: str) -> httpx2.Response:
    """Wait until a starting server answers *path*, and return the answer."""

    async def ready() -> httpx2.Response | None:
        response = await client.get(path)
        return response if response.is_success else None

    return await until(f"{client.base_url}{path}", ready)


async def signed_in(client: httpx2.AsyncClient) -> None:
    """Wait until a restarted Jellyfin or Emby takes requests with a key.

    Its public information answers before the rest does.
    """
    await _answers(client, "/System/Info")


def _library_options(library: MediaLibrary) -> dict[str, Any]:
    """Read NFO files alone: no outside service, and nothing taken from videos."""
    return {
        "PathInfos": [{"Path": library.server_path}],
        "EnableRealtimeMonitor": False,
        "EnableChapterImageExtraction": False,
        "ExtractChapterImagesDuringLibraryScan": False,
        "SaveLocalMetadata": False,
        "MetadataSavers": list[str](),
        "LocalMetadataReaderOrder": ["Nfo"],
        "TypeOptions": [
            {
                "Type": kind,
                "MetadataFetchers": list[str](),
                "ImageFetchers": list[str](),
            }
            for kind in _KINDS[library.media_type][1]
        ],
    }


async def _scan(client: httpx2.AsyncClient) -> None:
    """Scan every library, and wait until the server says the scan is over."""

    async def task() -> dict[str, Any]:
        rows = (await client.get("/ScheduledTasks")).raise_for_status().json()
        # Emby has tasks without a key.
        return next(row for row in rows if row.get("Key") == _SCAN)

    before = (await task()).get("LastExecutionResult")
    (await client.post("/Library/Refresh")).raise_for_status()

    async def scanned() -> bool | None:
        now = await task()
        result = now.get("LastExecutionResult")
        return True if now["State"] == "Idle" and result != before else None

    await until("the library scan", scanned)


async def media_browser(
    server: str,
    url: str,
    *,
    libraries: tuple[MediaLibrary, ...] = LIBRARIES,
    transport: httpx2.AsyncBaseTransport | None = None,
) -> str:
    """Set up a new Jellyfin or Emby, and return its API key.

    Emby's published specification leaves out its first run, which its web app
    asks for as Jellyfin's does.
    """
    emby = server == "emby"
    client = httpx2.AsyncClient(
        base_url=f"{url}/emby" if emby else url,
        timeout=120,
        transport=transport,
        headers={"X-Emby-Authorization" if emby else "Authorization": _CLIENT},
    )
    async with client:

        async def post(
            path: str,
            body: dict[str, Any] | None = None,
            params: Mapping[str, str | list[str]] | None = None,
        ) -> httpx2.Response:
            return (
                await client.post(path, json=body, params=params)
            ).raise_for_status()

        await _answers(client, "/System/Info/Public")
        await _answers(client, "/Startup/Configuration")
        await post(
            "/Startup/Configuration",
            {
                "UICulture": "en-US",
                "MetadataCountryCode": "US",
                "PreferredMetadataLanguage": "en",
            },
        )
        # Jellyfin makes the first user when it is first asked for them.
        (await client.get("/Startup/User")).raise_for_status()
        await post("/Startup/User", {"Name": _USER, "Password": _PASSWORD})
        await post("/Startup/Complete")
        session = (
            await post(
                "/Users/AuthenticateByName", {"Username": _USER, "Pw": _PASSWORD}
            )
        ).json()
        token = str(session["AccessToken"])
        client.headers.update(
            {"X-Emby-Token": token}
            if emby
            else {"Authorization": f'{_CLIENT}, Token="{token}"'}
        )
        await post("/Auth/Keys", params={"App" if emby else "app": _APP})
        keys = (await client.get("/Auth/Keys")).raise_for_status().json()["Items"]
        for library in libraries:
            kind = _KINDS[library.media_type][0]
            options = _library_options(library)
            if emby:
                await post(
                    "/Library/VirtualFolders",
                    {
                        "Name": library.name,
                        "CollectionType": kind,
                        "Paths": [library.server_path],
                        "LibraryOptions": options,
                        "RefreshLibrary": False,
                    },
                )
            else:
                await post(
                    "/Library/VirtualFolders",
                    {"LibraryOptions": options},
                    {
                        "name": library.name,
                        "collectionType": kind,
                        "paths": [library.server_path],
                        "refreshLibrary": "false",
                    },
                )
        await _scan(client)
        return next(str(key["AccessToken"]) for key in keys if key["AppName"] == _APP)


#: Work Plex would otherwise start by itself on the generated videos, which
#: changes titles under the checks.
_PLEX_PREFERENCES = {
    "GenerateBIFBehavior": "never",
    "GenerateChapterThumbBehavior": "never",
    "GenerateIntroMarkerBehavior": "never",
    "GenerateCreditsMarkerBehavior": "never",
    "GenerateAdMarkerBehavior": "never",
    "GenerateVADBehavior": "never",
    "LoudnessAnalysisBehavior": "never",
    "MusicAnalysisBehavior": "never",
}
#: Each detail Plex is told: the field, its values and which one a title has.
_PLEX_DETAILS: tuple[tuple[str, tuple[str, ...], Callable[[Title], str]], ...] = (
    ("genre[0].tag.tag", GENRES, lambda title: title.genre),
    ("label[0].tag.tag", TAGS, lambda title: title.tag),
    ("contentRating.value", RATINGS, lambda title: title.rating),
)


async def plex(
    url: str,
    *,
    libraries: tuple[MediaLibrary, ...] = LIBRARIES,
    transport: httpx2.AsyncBaseTransport | None = None,
) -> str:
    """Set up a new Plex without an account, and return the token to send it."""
    client = httpx2.AsyncClient(
        base_url=url,
        timeout=120,
        transport=transport,
        headers={"Accept": "application/json"},
    )
    async with client:

        async def container(path: str, **params: str | int) -> dict[str, Any]:
            response = await client.get(path, params=params)
            return response.raise_for_status().json()["MediaContainer"]

        # Plex answers some paths while it still starts, and lists its
        # preferences only once it is done.
        settings = (await _answers(client, "/:/prefs")).json()["MediaContainer"][
            "Setting"
        ]
        known = {str(row["id"]) for row in settings}
        (
            await client.put(
                "/:/prefs",
                params={
                    **{key: "0" for key in known if key.startswith("ButlerTask")},
                    **{k: v for k, v in _PLEX_PREFERENCES.items() if k in known},
                },
            )
        ).raise_for_status()
        await _answers(client, "/library/sections")
        for library in libraries:
            kind = PLEX_TYPES[library.media_type.value]
            section = (
                (
                    await client.post(
                        "/library/sections",
                        params={
                            "name": library.name,
                            "type": library.media_type.value,
                            "agent": "tv.plex.agents.none",
                            "scanner": _PLEX_SCANNERS[library.media_type],
                            "language": "xn",
                            "location": library.server_path,
                        },
                    )
                )
                .raise_for_status()
                .json()["MediaContainer"]["Directory"][0]["key"]
            )

            async def scanned(
                section: str = section,
                kind: int = kind,
                expected: int = len(library.titles),
            ) -> list[dict[str, Any]] | None:
                rows = (
                    await container(
                        f"/library/sections/{section}/all",
                        **{
                            "type": kind,
                            "X-Plex-Container-Start": 0,
                            "X-Plex-Container-Size": PLEX_PAGE,
                        },
                    )
                ).get("Metadata", [])
                busy = (await container("/activities")).get("Activity", [])
                working = any(
                    str(activity["type"]).startswith("library.") for activity in busy
                )
                return rows if len(rows) == expected and not working else None

            rows = await until(f"Plex to scan {library.name}", scanned)
            await _describe_to_plex(client, section, kind, library, rows)
    return _NO_ACCOUNT


async def _describe_to_plex(
    client: httpx2.AsyncClient,
    section: str,
    kind: int,
    library: MediaLibrary,
    rows: list[dict[str, Any]],
) -> None:
    """Give Plex's titles the details the others read from NFO files.

    Titles of one value are edited together, as Plex's web app edits a
    selection.
    """
    named = {
        title: next(
            str(row["ratingKey"])
            for row in rows
            if str(row["title"]).startswith(title.name)
        )
        for title in library.titles
    }
    for field, values, value_of in _PLEX_DETAILS:
        for value in values:
            chosen = [key for title, key in named.items() if value_of(title) == value]
            if not chosen:
                continue
            lock = field.partition("[")[0].removesuffix(".value")
            (
                await client.put(
                    f"/library/sections/{section}/all",
                    params={
                        "type": str(kind),
                        "id": ",".join(chosen),
                        field: value,
                        f"{lock}.locked": "1",
                    },
                )
            ).raise_for_status()
