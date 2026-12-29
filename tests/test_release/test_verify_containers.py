"""Hold the checks against disposable servers to what those servers publish."""

lazy import json
lazy import os
lazy import re
lazy from collections.abc import Callable
lazy from pathlib import Path
lazy from typing import Any

lazy import httpx2
lazy import pytest
lazy import yaml

lazy from overture.domain import ServerType
lazy from overture.media_servers.jellyfin import collections as jellyfin_collections
lazy from scripts.verify import first_run
lazy from scripts.verify.containers import COMPOSE, SERVERS, Containers
lazy from scripts.verify.instance import Instance
lazy from scripts.verify.media import LIBRARIES, MOVIES
lazy from tests.helpers.provider_specs import ProviderSpec

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(autouse=True)
def no_waits(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("scripts.verify.containers._POLL_SECONDS", 0)


@pytest.mark.parametrize("rootless", [True, False])
def test_what_a_server_writes_belongs_to_whoever_runs_the_checks(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *, rootless: bool
) -> None:
    """The root of a rootless container is the user running Docker."""
    asked: list[dict[str, str] | None] = []

    def docker(*arguments: str | Path, env: dict[str, str] | None = None) -> str:
        if arguments[0] == "info":
            return "[name=seccomp name=rootless]" if rootless else "[name=seccomp]"
        asked.append(env)
        return ""

    monkeypatch.setattr("scripts.verify.containers._docker", docker)

    Containers(tmp_path, ("jellyfin",)).down()

    [env] = asked
    assert env is not None
    own = ("0", "0") if rootless else (str(os.getuid()), str(os.getgid()))
    assert (env["VERIFY_USER"], env["VERIFY_GROUP"]) == own


def _media_browser(
    server: str, seen: list[httpx2.Request]
) -> Callable[[httpx2.Request], httpx2.Response]:
    """A new server whose scan takes a while, and which starts up slowly."""
    starting = iter([True, True])
    results: list[object] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        if next(starting, False):
            return httpx2.Response(503)
        seen.append(request)
        path = request.url.path.removeprefix("/emby")
        match path:
            case "/Users/AuthenticateByName":
                return httpx2.Response(200, json={"AccessToken": "session"})
            case "/Auth/Keys" if request.method == "GET":
                keys = [
                    {"AppName": "Another", "AccessToken": "other"},
                    {"AppName": "Overture verify", "AccessToken": f"{server}-key"},
                ]
                return httpx2.Response(200, json={"Items": keys})
            case "/Library/Refresh":
                results.append("running")
                return httpx2.Response(204)
            case "/ScheduledTasks":
                task: dict[str, Any] = {"Key": "RefreshLibrary", "State": "Idle"}
                if results:
                    results.append("read")
                    done = len(results) > len(["running", "read"])
                    task["State"] = "Idle" if done else "Running"
                    if done:
                        task["LastExecutionResult"] = {"Status": "Completed"}
                # Emby lists tasks without a key.
                return httpx2.Response(200, json=[{"Name": "Other"}, task])
            case _:
                return httpx2.Response(200, json={})

    return handler


@pytest.mark.parametrize("server", [ServerType.JELLYFIN, ServerType.EMBY])
async def test_a_first_run_sends_requests_its_server_publishes(
    server: ServerType,
) -> None:
    seen: list[httpx2.Request] = []
    key = await first_run.media_browser(
        server.value,
        "http://server.test",
        transport=httpx2.MockTransport(_media_browser(server.value, seen)),
    )
    assert key == f"{server.value}-key"

    emby = server is ServerType.EMBY
    spec = ProviderSpec(server.value, "/emby" if emby else "")
    folder = "AddVirtualFolder" if emby else "AddVirtualFolderDto"
    added: list[httpx2.Request] = []
    for request in seen:
        # Emby publishes nothing about its first run.
        if emby and "/Startup/" in request.url.path:
            continue
        spec.check(request)
        if request.url.path.endswith("/Library/VirtualFolders"):
            added.append(request)
            schemas = spec.document["components"]["schemas"]
            name = next(name for name in schemas if name.endswith(folder))
            body = json.loads(request.content)
            spec.validate(body, {"$ref": f"#/components/schemas/{name}"})
            # Nothing may ask a service outside the test for a title's details.
            assert all(
                options["MetadataFetchers"] == options["ImageFetchers"] == []
                for options in body["LibraryOptions"]["TypeOptions"]
            )
    assert len(added) == len(LIBRARIES)


async def test_plex_is_told_every_titles_details() -> None:
    sections: dict[str, dict[str, dict[str, Any]]] = {}
    titles = {library.name: library.titles for library in LIBRARIES}

    def handler(request: httpx2.Request) -> httpx2.Response:
        # A server without an account refuses a request with a token.
        assert "X-Plex-Token" not in request.headers
        params = request.url.params
        container: dict[str, Any] = {}
        path = request.url.path
        if path == "/:/prefs" and request.method == "GET":
            container = {"Setting": [{"id": "ButlerTaskCleanOldBundles"}]}
        elif path == "/:/prefs":
            assert dict(params) == {"ButlerTaskCleanOldBundles": "0"}
        elif path == "/library/sections" and request.method == "POST":
            key = str(len(sections) + 1)
            sections[key] = {
                f"{key}{title.number}": {"title": title.folder}
                for title in titles[params["name"]]
            }
            container = {"Directory": [{"key": key}]}
        elif found := re.fullmatch(r"/library/sections/(\d+)/all", path):
            # Plex says it will refuse a listing without one.
            assert request.method == "PUT" or "X-Plex-Container-Size" in params
            rows = sections[found[1]]
            if request.method == "PUT":
                for key in params["id"].split(","):
                    rows[key] |= {
                        name: value
                        for name, value in params.items()
                        if name not in {"id", "type"}
                    }
            container = {"Metadata": [{"ratingKey": key, **rows[key]} for key in rows]}
        return httpx2.Response(200, json={"MediaContainer": container})

    assert await first_run.plex(
        "http://plex.test", transport=httpx2.MockTransport(handler)
    )

    held = {row["title"]: row for rows in sections.values() for row in rows.values()}
    for library in LIBRARIES:
        for title in library.titles:
            assert held[title.folder] == {
                "title": title.folder,
                "genre[0].tag.tag": title.genre,
                "genre.locked": "1",
                "label[0].tag.tag": title.tag,
                "label.locked": "1",
                "contentRating.value": title.rating,
                "contentRating.locked": "1",
            }


def test_one_request_cannot_hold_every_movie() -> None:
    assert jellyfin_collections.MEMBER_BATCH < MOVIES


def test_the_images_are_pinned_and_give_the_ffmpeg_overture_ships() -> None:
    images = {
        name: service["image"]
        for name, service in yaml.safe_load(COMPOSE.read_text())["services"].items()
    }
    assert set(SERVERS) < set(images)
    for image in images.values():
        assert re.fullmatch(r"[\w./-]+:[\w.-]+@sha256:[0-9a-f]{64}", image), image
    assert f"FROM {images['ffmpeg']} " in (ROOT / "Dockerfile").read_text()


def test_the_checked_overture_gets_none_of_the_callers_settings(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("MEDIA_SERVERS", "Mine")
    monkeypatch.setenv("MEDIA_SERVER_MINE_API_KEY", "secret")
    instance = Instance(tmp_path / "overture", tmp_path / "tools")
    servers = {"jellyfin": ("http://127.0.0.1:1", "key")}
    environment = instance.environment(servers, tmp_path / "media")
    assert environment["MEDIA_SERVERS"] == "jellyfin"
    assert "secret" not in environment.values()
    assert environment["OVERTURE_CONFIG_DIR"] == str(tmp_path / "overture")
