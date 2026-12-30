"""Collections kept on Jellyfin and Emby servers, as BoxSets."""

lazy import base64
lazy import json
lazy from itertools import count
lazy from typing import Any

lazy import httpx2
lazy import pytest

lazy from overture.domain import ArtType, CollectionOrder, DeliveryChannel, MediaType
lazy from overture.media_servers.adapters import PlacedCollection
lazy from overture.media_servers.errors import MediaServerError
lazy from overture.media_servers.jellyfin.provider import JellyfinProvider
lazy from tests.helpers.scripted_servers import (
    Scripted,
    answer,
    details,
    items,
    query,
)

type MediaBrowser = Scripted[JellyfinProvider]

_FOLDER = "/config/data/collections/Saga [boxset]"
_MEMBERS = "/Collections/box/Items"


def _boxsets(server: MediaBrowser, *boxsets: dict[str, Any], **members: Any) -> None:
    """Have the server hold these BoxSets, and *members* by BoxSet ID."""

    def listed(request: httpx2.Request) -> httpx2.Response:
        asked = query(request)
        if parent := asked.get("parentId"):
            return items(*({"Id": key} for key in members.get(parent, [])))(request)
        ids = asked.get("ids")
        return items(*(row for row in boxsets if ids in {None, row["Id"]}))(request)

    server.routes["/Items"] = listed


def _editable_members(
    server: MediaBrowser, *held: str, undone: int = 0, unlisted: str = ""
) -> list[str]:
    """Have the server hold *held* in one BoxSet and take changes of its members.

    It undoes the first *undone* removals, and never lists *unlisted*. Returns
    the members, as they stand.
    """
    members = list(held)
    undoing = iter(range(undone))

    def change(request: httpx2.Request) -> httpx2.Response:
        ids = query(request)["ids"].split(",")
        if request.method == "POST":
            members.extend(key for key in ids if key not in {*members, unlisted})
        elif next(undoing, None) is None:
            members[:] = [key for key in members if key not in ids]
        return httpx2.Response(204)

    _boxsets(server, box=members)
    server.routes[_MEMBERS] = change
    return members


def _member_writes(server: MediaBrowser) -> list[tuple[str, str]]:
    """The method and members of each membership write sent."""
    return [
        (request.method, query(request)["ids"])
        for request in server.requests
        if server.path(request) == _MEMBERS
    ]


async def test_boxsets_are_listed_with_their_folder_and_members(
    media_browser: MediaBrowser,
) -> None:
    saga = {
        "Id": "box",
        "Name": "Saga",
        "Overview": "Every part",
        "ProviderIds": {"Tmdb": "10"},
        "Path": _FOLDER,
        "ImageTags": {"Primary": "tag"},
        "DateCreated": "2026-01-01T00:00:00Z",
    }
    custom = {"Id": "custom", "Name": "Favourites", "ProviderIds": {"Tmdb": "x"}}
    _boxsets(media_browser, saga, custom, box=["m1", "m2"])
    collections = media_browser.provider.collections

    listed, other = await collections.list_all()

    assert (listed.id, listed.title, listed.summary) == ("box", "Saga", "Every part")
    assert (listed.tmdb_id, listed.path) == (10, _FOLDER)
    assert listed.member_ids == ("m1", "m2")
    # BoxSets are kept outside the libraries: the sync asks the members.
    assert (listed.media_type, listed.library_id) == (None, None)
    assert listed.thumb_url is not None
    assert listed.thumb_url.startswith(f"{media_browser.base}/Items/box/Images/Primary")
    assert listed.art_url is None
    assert listed.added_at is not None
    assert (other.tmdb_id, other.member_ids) == (None, ())
    assert await collections.find("1:movies", "saga") == PlacedCollection(
        "box", _FOLDER
    )
    assert await collections.find("1:movies", "Sag") is None
    assert await collections.exists("box")
    assert not await collections.exists("gone")


async def test_members_are_listed_to_someone_who_sees_every_library(
    media_browser: MediaBrowser, jellyfin: MediaBrowser
) -> None:
    _boxsets(media_browser, box=["m1"])

    assert await media_browser.provider.collections.member_ids("box") == ["m1"]

    # Jellyfin lists a BoxSet's items to a user only, Emby to an API key.
    asked = query(media_browser.requests[-1])
    administrator = "admin" if media_browser.kind is jellyfin.kind else None
    assert asked.get("userId") == administrator


async def test_members_are_not_listed_without_an_administrator(
    jellyfin: MediaBrowser,
) -> None:
    jellyfin.routes["/Users"] = answer([{"Id": "viewer", "Policy": None}])

    with pytest.raises(MediaServerError, match="Jellyfin has no administrator"):
        await jellyfin.provider.collections.member_ids("box")


async def test_a_boxset_is_made_locked_with_what_one_request_holds(
    media_browser: MediaBrowser,
) -> None:
    _boxsets(media_browser, {"Id": "box", "Path": _FOLDER})
    media_browser.routes["/Collections"] = answer({"Id": "box"})
    ids = [f"{index:032x}" for index in range(300)]

    placed = await media_browser.provider.collections.create(
        "1:movies", "Saga", MediaType.MOVIE, ids
    )

    assert placed == PlacedCollection("box", _FOLDER)
    [creation, *_] = media_browser.requests
    # An unlocked BoxSet takes the name and art of the TMDB collection its
    # title resembles.
    assert query(creation) == {
        "name": "Saga",
        "ids": ",".join(ids[:200]),
        "isLocked": "true",
    }
    # Kestrel refuses a request line past 8 KiB.
    assert len(str(creation.url)) < 8192


async def test_a_creation_answered_without_an_id_fails(
    media_browser: MediaBrowser,
) -> None:
    media_browser.routes["/Collections"] = answer({})

    with pytest.raises(MediaServerError):
        await media_browser.provider.collections.create(
            "1:movies", "Saga", MediaType.MOVIE, ["m1"]
        )


async def test_a_boxset_is_deleted_as_the_item_it_is(
    media_browser: MediaBrowser,
) -> None:
    media_browser.routes["/Items/box"] = answer(status=204)

    await media_browser.provider.collections.delete("box")

    assert media_browser.writes == [("DELETE", "/Items/box")]


@pytest.mark.parametrize(
    ("append", "writes", "added", "removed"),
    [
        (False, [("POST", "m3"), ("DELETE", "m1")], 1, 1),
        (True, [("POST", "m3")], 1, 0),
    ],
)
async def test_members_change_by_what_differs(
    media_browser: MediaBrowser,
    *,
    append: bool,
    writes: list[tuple[str, str]],
    added: int,
    removed: int,
) -> None:
    _editable_members(media_browser, "m1", "m2")

    write = await media_browser.provider.collections.set_members(
        "box", ["m2", "m3"], order=CollectionOrder.TITLE_ASC, append=append
    )

    assert (write.added, write.removed) == (added, removed)
    assert _member_writes(media_browser) == writes


async def test_a_member_change_the_server_undoes_is_written_again(
    media_browser: MediaBrowser,
) -> None:
    members = _editable_members(media_browser, "m1", "m2", undone=1)

    write = await media_browser.provider.collections.set_members(
        "box", ["m2", "m3"], order=CollectionOrder.TITLE_ASC
    )

    assert members == ["m2", "m3"]
    # What was undone is sent again, and counted once.
    assert _member_writes(media_browser) == [
        ("POST", "m3"),
        ("DELETE", "m1"),
        ("DELETE", "m1"),
    ]
    assert (write.added, write.removed) == (1, 1)


async def test_a_member_the_server_never_lists_is_not_sent_forever(
    media_browser: MediaBrowser,
) -> None:
    _editable_members(media_browser, "m1", unlisted="m2")

    await media_browser.provider.collections.set_members(
        "box", ["m1", "m2"], order=CollectionOrder.TITLE_ASC
    )

    assert _member_writes(media_browser) == [("POST", "m2")] * 3


async def test_many_members_go_in_several_requests_each_sent_again_on_failure(
    media_browser: MediaBrowser,
) -> None:
    _editable_members(media_browser)
    change = media_browser.routes[_MEMBERS]
    ids = [f"{index:032x}" for index in range(450)]
    failures = [httpx2.Response(503)]
    media_browser.routes[_MEMBERS] = lambda request: (
        failures.pop() if failures else change(request)
    )

    await media_browser.provider.collections.set_members(
        "box", ids, order=CollectionOrder.TITLE_ASC
    )

    sent = [
        request
        for request in media_browser.requests
        if media_browser.path(request) == _MEMBERS
    ]
    batches = [query(request)["ids"].split(",") for request in sent]
    assert [len(batch) for batch in batches] == [200, 200, 200, 50]
    assert batches[0] == batches[1]
    assert [key for batch in batches[1:] for key in batch] == ids
    assert max(len(str(request.url)) for request in sent) < 8192


async def test_a_refresh_emby_starts_does_not_undo_the_texts_written_after_it(
    emby: MediaBrowser,
) -> None:
    boxset = {"Id": "box", "Overview": "", "LockData": True, "Etag": "0"}
    members: list[str] = []
    refreshes: list[dict[str, str | bool]] = []

    def membership(request: httpx2.Request) -> httpx2.Response:
        members.append(query(request)["ids"])
        refreshes.append({"Overview": boxset["Overview"]})
        return httpx2.Response(200, json={"Id": "box"})

    def read(request: httpx2.Request) -> httpx2.Response:
        if "parentId" in query(request):
            return items(*({"Id": key} for key in members))(request)
        answered = items(dict(boxset))(request)
        # A refresh saves the texts it began with, a while after its start.
        if refreshes:
            boxset.update(refreshes.pop(0), Etag=f"{boxset['Etag']}+")
        return answered

    def written(request: httpx2.Request) -> httpx2.Response:
        boxset.update(json.loads(request.content))
        return httpx2.Response(204)

    def edited(request: httpx2.Request) -> httpx2.Response:
        return answer(dict(boxset))(request)

    emby.routes |= {
        "/Items": read,
        "/Collections": membership,
        _MEMBERS: membership,
        "/Users/admin/Items/box": edited,
        "/Items/box": written,
    }
    collections = emby.provider.collections

    await collections.create("1:movies", "Saga", MediaType.MOVIE, ["m1"])
    await collections.update_details("box", "1:movies", details(summary="First"))
    assert (refreshes, boxset["Overview"]) == ([], "First")

    await collections.set_members("box", ["m1", "m2"], order=CollectionOrder.TITLE_ASC)
    await collections.update_details("box", "1:movies", details(summary="Second"))
    assert (refreshes, boxset["Overview"]) == ([], "Second")


async def test_emby_is_not_waited_for_when_no_member_changes(
    emby: MediaBrowser,
) -> None:
    _boxsets(emby, box=["m1"])

    await emby.provider.collections.set_members(
        "box", ["m1"], order=CollectionOrder.TITLE_ASC
    )

    [listing] = emby.requests
    assert query(listing)["parentId"] == "box"


async def test_a_boxset_emby_never_stops_saving_is_not_waited_for_forever(
    emby: MediaBrowser,
) -> None:
    versions = count()

    def saved_again(request: httpx2.Request) -> httpx2.Response:
        boxset = {"Id": "box", "Etag": str(next(versions)), "Path": _FOLDER}
        return items(boxset)(request)

    emby.routes |= {"/Items": saved_again, "/Collections": answer({"Id": "box"})}

    placed = await emby.provider.collections.create(
        "1:movies", "Saga", MediaType.MOVIE, ["m1"]
    )

    assert placed == PlacedCollection("box", _FOLDER)


def _editor(server: MediaBrowser, item: dict[str, Any]) -> None:
    """Have the server's metadata editor read *item*, and take its update."""
    server.routes |= {
        "/Users/admin/Items/box": answer(item),
        "/Items/box": lambda request: (
            answer(item) if request.method == "GET" else answer(status=204)
        )(request),
    }


async def _updated(server: MediaBrowser, **changes: Any) -> dict[str, Any]:
    """The item an update of the BoxSet's details sends."""
    await server.provider.collections.update_details(
        "box", "1:movies", details(**changes)
    )
    return json.loads(server.requests[-1].content)


async def test_details_are_written_into_the_whole_item(
    media_browser: MediaBrowser, emby: MediaBrowser
) -> None:
    held = {"Id": "box", "LockData": True, "Genres": ["Kept"]}
    _editor(media_browser, {**held, "LockedFields": ["Cast", "Name"]})
    is_emby = media_browser.kind is emby.kind

    sent = await _updated(
        media_browser,
        summary="All parts",
        sort_title="Saga 1",
        order=CollectionOrder.RELEASE_ASC,
    )

    # Changing the item's own lock would lock or unlock every item it holds.
    assert sent.items() >= held.items()
    assert (sent["Name"], sent["Overview"]) == ("Saga", "All parts")
    assert (sent["DisplayOrder"], sent["ForcedSortName"]) == ("PremiereDate", "Saga 1")
    # Jellyfin refuses SortName as a locked field; Emby needs it to be one.
    sort_lock = ["SortName"] if is_emby else []
    assert sent["LockedFields"] == ["Cast", "Name", "Overview", *sort_lock]
    assert sent.get("SortName") == ("Saga 1" if is_emby else None)


async def test_cleared_details_are_handed_back_to_the_server(
    media_browser: MediaBrowser,
) -> None:
    locked = ["Name", "Overview", "SortName"]
    held = {"Id": "box", "LockData": False, "SortName": "A", "ForcedSortName": "A"}
    _editor(media_browser, {**held, "LockedFields": locked})

    sent = await _updated(media_browser)

    assert (sent["Overview"], sent["ForcedSortName"]) == ("", None)
    assert sent["DisplayOrder"] == "SortName"
    assert "Overview" not in sent["LockedFields"]


@pytest.mark.parametrize("item", [{"Id": "box"}, {"Id": "other", "LockData": True}])
async def test_an_item_not_read_whole_is_not_written(
    media_browser: MediaBrowser, item: dict[str, Any]
) -> None:
    _editor(media_browser, item)

    with pytest.raises(MediaServerError, match="whole"):
        await _updated(media_browser)

    assert media_browser.writes == []


@pytest.mark.parametrize(
    ("art_type", "slot"),
    [(ArtType.POSTER, "Primary"), (ArtType.BACKGROUND, "Backdrop/0")],
)
async def test_artwork_is_uploaded_in_base64_over_the_image_shown(
    media_browser: MediaBrowser, art_type: ArtType, slot: str
) -> None:
    media_browser.routes["*"] = answer(status=204)

    await media_browser.provider.collections.upload_art(
        "box", art_type, b"image", "image/png"
    )

    [upload] = media_browser.requests
    assert media_browser.path(upload) == f"/Items/box/Images/{slot}"
    assert upload.headers["Content-Type"] == "image/png"
    assert base64.b64decode(upload.content) == b"image"


def test_only_jellyfin_plays_a_collections_theme(
    jellyfin: MediaBrowser, emby: MediaBrowser
) -> None:
    assert jellyfin.provider.collections.themes is DeliveryChannel.FILE
    assert emby.provider.collections.themes is None
