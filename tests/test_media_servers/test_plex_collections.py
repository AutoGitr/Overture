"""Collections kept on a Plex server."""

lazy import asyncio
lazy from functools import partial
lazy from typing import Any

lazy import httpx2
lazy import pytest

lazy from overture.domain import (
    ArtType,
    CollectionFiltering,
    CollectionMode,
    CollectionOrder,
    MediaType,
)
lazy from overture.media_servers.adapters import PlacedCollection
lazy from overture.media_servers.collections import SmartCollections, UploadThemes
lazy from overture.media_servers.errors import MediaServerError
lazy from overture.media_servers.plex.collections import longest_ordered_run
lazy from overture.media_servers.plex.provider import PlexProvider
lazy from tests.helpers.scripted_servers import (
    URL,
    Scripted,
    answer,
    details,
    plex_rows,
)

type Plex = Scripted[PlexProvider]

LIBRARY = "server://machine/com.plexapp.plugins.library/library"
FIELDS = "/library/sections/1/all"
MANAGE = "/hubs/sections/1/manage"


def _hubs(*hubs: dict[str, Any]) -> dict[str, Any]:
    return {"MediaContainer": {"Hub": hubs}}


def _smart(plex: Plex) -> SmartCollections:
    assert plex.provider.collections.smart is not None
    return plex.provider.collections.smart


def _params(plex: Plex, method: str, path: str) -> list[dict[str, str]]:
    """What each request of *method* to *path* was sent with."""
    return [
        dict(request.url.params)
        for request in plex.requests
        if (request.method, plex.path(request)) == (method, path)
    ]


async def test_collections_are_listed_with_their_library_members_and_theme(
    plex: Plex,
) -> None:
    thumb, theme = "/library/metadata/40/thumb/1", "/library/metadata/40/theme/2"
    art = "/library/metadata/40/art/3"
    saga = {
        "ratingKey": "40",
        "title": "Saga",
        "titleSort": "Films 1",
        "summary": "All of it",
        "addedAt": 1_700_000_000,
    }
    plex.routes |= {
        "/library/sections/all": plex_rows(
            {"key": "1", "type": "movie"}, {"key": "2", "type": "show"}, key="Directory"
        ),
        "/library/sections/1/collections": plex_rows(
            {**saga, "thumb": thumb, "art": art, "theme": theme, "collectionSort": "2"}
        ),
        "/library/sections/2/collections": plex_rows({"ratingKey": "50", "smart": "1"}),
        "/library/collections/40/children": plex_rows({"ratingKey": "10"}),
        "/library/collections/50/children": plex_rows(),
    }

    movies, shows = await plex.provider.collections.list_all()

    assert (movies.id, movies.title, movies.member_ids) == ("40", "Saga", ("10",))
    assert (movies.media_type, movies.library_id) == (MediaType.MOVIE, "1:1")
    assert (movies.summary, movies.sort_title) == ("All of it", "Films 1")
    assert (movies.thumb_url, movies.art_url) == (f"{URL}{thumb}", f"{URL}{art}")
    assert movies.theme_id == theme
    assert movies.order_type is CollectionOrder.CUSTOM
    assert movies.added_at is not None
    assert (shows.media_type, shows.smart, shows.theme_id, shows.tmdb_id) == (
        MediaType.SHOW,
        True,
        None,
        None,
    )
    assert (shows.summary, shows.sort_title, shows.art_url) == (None, None, None)
    # Plex names no order for a collection in its own, by release date.
    assert shows.order_type is CollectionOrder.RELEASE_ASC


async def test_members_are_read_four_collections_at_a_time_in_the_listed_order(
    plex: Plex, monkeypatch: pytest.MonkeyPatch
) -> None:
    keys = [str(index) for index in range(5)]
    plex.routes |= {
        "/library/sections/all": plex_rows(
            {"key": "1", "type": "movie"}, key="Directory"
        ),
        "/library/sections/1/collections": plex_rows(
            *({"ratingKey": key} for key in keys)
        ),
    }
    collections = plex.provider.collections
    reading = most = 0

    async def member_ids(server_collection_id: str) -> list[str]:
        nonlocal reading, most
        reading += 1
        most = max(most, reading)
        await asyncio.sleep(0)
        reading -= 1
        return [f"{server_collection_id}-member"]

    monkeypatch.setattr(collections, "member_ids", member_ids)

    found = await collections.list_all()

    assert [(row.id, row.member_ids) for row in found] == [
        (key, (f"{key}-member",)) for key in keys
    ]
    assert most == 4


async def test_collections_are_made_found_and_deleted_on_the_server(plex: Plex) -> None:
    saga = {"ratingKey": "40", "title": "Saga"}
    plex.routes |= {
        "/library/collections": plex_rows(saga),
        "/library/sections/1/collections": plex_rows(saga),
        "/library/metadata/40": answer(),
    }
    collections = plex.provider.collections

    made = await collections.create("1:1", "Saga", MediaType.MOVIE, ["10", "11"])
    await collections.create("1:1", "Charts", MediaType.MOVIE, [])

    assert made == PlacedCollection("40") == await collections.find("1:1", "SAGA")
    assert await collections.find("1:1", "Other") is None
    assert await collections.exists("40")
    assert not await collections.exists("41")
    await collections.delete("40")
    made_with, empty = _params(plex, "POST", "/library/collections")
    assert made_with == {
        "sectionId": "1",
        "title": "Saga",
        "smart": "0",
        "type": "1",
        "uri": f"{LIBRARY}/metadata/10,11",
    }
    # A separator is a collection that holds nothing.
    assert empty["uri"] == f"{LIBRARY}/metadata"
    assert plex.writes[-1] == ("DELETE", "/library/metadata/40")


async def test_a_smart_collection_is_kept_by_its_filter(plex: Plex) -> None:
    content = "/library/sections/1/all?type=1&genre=5&sort=titleSort"
    plex.routes |= {
        "/library/collections": plex_rows({"ratingKey": "40", "smart": "1"}),
        "/library/collections/40/items": answer(),
        "/library/metadata/40": plex_rows({"ratingKey": "40", "content": content}),
        "/library/metadata/41": plex_rows({"ratingKey": "41"}),
    }
    smart = _smart(plex)

    made = await smart.create("1:1", "Recent", MediaType.MOVIE, "year=2000")
    await smart.update_filter("40", "1:1", MediaType.MOVIE, "")

    assert made == PlacedCollection("40", smart=True)
    assert [request.url.params["uri"] for request in plex.requests] == [
        f"{LIBRARY}/sections/1/all?type=1&year=2000",
        f"{LIBRARY}/sections/1/all?type=1",
    ]
    assert await smart.filter_of("40") == "genre=5&sort=titleSort"
    with pytest.raises(MediaServerError, match="returned no filter"):
        await smart.filter_of("41")


async def test_a_filter_preview_sends_the_filter_with_the_page_bounds(
    plex: Plex,
) -> None:
    rows = {"Metadata": [{"ratingKey": "10"}]}
    plex.routes[FIELDS] = answer({"MediaContainer": {**rows, "totalSize": 7}})
    find = partial(_smart(plex).find_matching, "1:1", MediaType.MOVIE)

    assert await find("title%3D=Alien", 1) == (7, ["10"])

    [sent] = _params(plex, "GET", FIELDS)
    assert (sent["type"], sent["title="], sent["X-Plex-Container-Size"]) == (
        "1",
        "Alien",
        "1",
    )
    plex.routes[FIELDS] = answer({"MediaContainer": rows})
    assert await find("", 5) == (1, ["10"])


async def test_a_server_that_does_not_name_what_it_made_is_an_error(plex: Plex) -> None:
    collections = plex.provider.collections
    plex.routes |= {
        "/library/collections": plex_rows(),
        "/library/metadata/11/themes": answer(),
        "/library/metadata/11": plex_rows({"ratingKey": "11"}),
    }

    for make in (
        partial(collections.create, member_ids=["10"]),
        partial(_smart(plex).create, filter_query=""),
    ):
        with pytest.raises(MediaServerError, match="did not return the new"):
            await make("1:1", "Saga", MediaType.MOVIE)
    assert isinstance(collections.themes, UploadThemes)
    with pytest.raises(MediaServerError, match="did not return the uploaded"):
        await collections.themes.upload("11", b"theme")


async def test_artwork_and_themes_are_uploaded_as_they_are(plex: Plex) -> None:
    plex.routes |= {
        "*": answer(),
        "/library/metadata/40": plex_rows({"ratingKey": "40", "theme": "/t/1"}),
    }
    collections = plex.provider.collections
    themes = collections.themes
    assert isinstance(themes, UploadThemes)

    assert await themes.upload("40", b"mp3") == "/t/1"
    await themes.delete_theme("40")
    await collections.upload_art("40", ArtType.POSTER, b"image", "image/png")
    await collections.upload_art("40", ArtType.BACKGROUND, b"wide", "image/jpeg")

    # Plex locks a theme it is sent or loses, which a refresh would then leave.
    unlock = ("PUT", "/library/metadata/40")
    assert plex.writes == [
        ("POST", "/library/metadata/40/themes"),
        unlock,
        ("DELETE", "/library/metadata/40/theme"),
        unlock,
        ("POST", "/library/metadata/40/posters"),
        ("POST", "/library/metadata/40/arts"),
    ]
    assert [
        (request.content, request.headers["Content-Type"])
        for request in plex.requests
        if request.method == "POST"
    ] == [(b"mp3", "audio/mpeg"), (b"image", "image/png"), (b"wide", "image/jpeg")]


@pytest.mark.parametrize(
    ("wanted", "order", "append", "held", "writes"),
    [
        (["1", "2"], CollectionOrder.CUSTOM, False, (2, 0, 0), []),
        (
            ["3", "1"],
            CollectionOrder.CRITIC_RATING_DESC,
            False,
            (2, 1, 1),
            # Plex appends the new item after 1, so only 1 moves.
            [("PUT", ""), ("DELETE", "/2"), ("PUT", "/1/move")],
        ),
        # Plex sorts these itself.
        (
            ["3", "1", "2"],
            CollectionOrder.TITLE_ASC,
            False,
            (3, 1, 0),
            [("PUT", "")],
        ),
        (
            ["3"],
            CollectionOrder.CUSTOM,
            True,
            (3, 1, 0),
            [("PUT", ""), ("PUT", "/3/move")],
        ),
    ],
)
async def test_members_change_by_what_differs(
    plex: Plex,
    wanted: list[str],
    order: CollectionOrder,
    held: tuple[int, int, int],
    writes: list[tuple[str, str]],
    *,
    append: bool,
) -> None:
    plex.routes |= {
        "*": answer(),
        "/library/collections/40/children": plex_rows(
            {"ratingKey": "1"}, {"ratingKey": "2"}
        ),
    }

    write = await plex.provider.collections.set_members(
        "40", wanted, order=order, append=append
    )

    assert (len(write.held), write.added, write.removed) == held
    base = "/library/collections/40/items"
    assert plex.writes == [(method, f"{base}{path}") for method, path in writes]
    for sent in _params(plex, "PUT", base):
        assert sent == {"uri": f"{LIBRARY}/metadata/3"}
    for sent in _params(plex, "PUT", f"{base}/1/move"):
        assert sent == {"after": "3"}


@pytest.mark.parametrize(
    ("current", "wanted", "settled"),
    [
        (["a", "b", "c", "d"], ["a", "b", "c", "d"], {"a", "b", "c", "d"}),
        (["a", "b", "c", "new"], ["new", "a", "b", "c"], {"a", "b", "c"}),
        (["d", "a", "b", "c"], ["a", "b", "c", "d"], {"a", "b", "c"}),
        ([], ["a"], set[str]()),
    ],
)
def test_only_items_out_of_order_move(
    current: list[str], wanted: list[str], settled: set[str]
) -> None:
    assert longest_ordered_run(current, wanted) == settled


async def test_details_are_edited_through_the_section(plex: Plex) -> None:
    plex.routes |= {"*": answer(), MANAGE: answer(_hubs())}
    update = partial(plex.provider.collections.update_details, "40", "1:1")

    await update(
        details(
            sort_title="!Saga",
            mode=CollectionMode.HIDE_ITEMS,
            order=CollectionOrder.CRITIC_RATING_DESC,
            visible_home=True,
            filtering=CollectionFiltering.USER,
        )
    )
    await update(
        details(summary="Every part", smart=True, filtering=CollectionFiltering.USER)
    )

    # The section edits the collection, which renames its members' tag too.
    # An empty summary or sort title is handed back to the server, unlocked.
    edited = {
        "type": "18",
        "id": "40",
        "includeExternalMedia": "1",
        "title.value": "Saga",
        "title.locked": "1",
    }
    assert _params(plex, "PUT", FIELDS) == [
        {
            **edited,
            "summary.value": "",
            "summary.locked": "0",
            "titleSort.value": "!Saga",
            "titleSort.locked": "1",
        },
        {
            **edited,
            "summary.value": "Every part",
            "summary.locked": "1",
            "titleSort.value": "",
            "titleSort.locked": "0",
        },
    ]
    # Plex keeps an order it cannot sort by as its custom order. It refuses a
    # smart collection's sort and a regular collection's user filtering.
    assert _params(plex, "PUT", "/library/metadata/40/prefs") == [
        {"collectionMode": "1", "collectionSort": "2"},
        {"collectionMode": "-1", "collectionFilterBasedOnUser": "1"},
    ]
    assert _params(plex, "POST", MANAGE) == [
        {"promotedToOwnHome": "1", "metadataItemId": "40"}
    ]


async def test_a_smart_collections_filtering_is_kept_unless_it_is_chosen(
    plex: Plex,
) -> None:
    plex.routes["*"] = answer()

    await plex.provider.collections.update_details(
        "40", "1:1", details(smart=True, empty=True)
    )

    assert _params(plex, "PUT", "/library/metadata/40/prefs") == [
        {"collectionMode": "-1"}
    ]


async def test_an_empty_collection_is_edited_as_its_metadata_item_without_a_hub(
    plex: Plex,
) -> None:
    plex.routes |= {
        "/library/metadata/40": answer(),
        "/library/metadata/40/prefs": answer(),
    }

    await plex.provider.collections.update_details(
        "40", "1:1", details(visible_home=True, empty=True)
    )

    assert plex.sent() == [
        ("PUT", "/library/metadata/40"),
        ("PUT", "/library/metadata/40/prefs"),
    ]


@pytest.mark.parametrize(
    ("shown", "wanted", "written"),
    [
        ((1, 0, 0), {"visible_home": True}, None),
        ((1, 0, 0), {}, (0, None, None)),
        ((0, 0, 0), {"visible_shared": True, "visible_library": True}, (0, 1, 1)),
        ((0, 1, 1), {}, (0, 0, 0)),
    ],
)
async def test_a_collections_hub_is_written_where_its_visibility_changes(
    plex: Plex,
    shown: tuple[int, int, int],
    wanted: dict[str, bool],
    written: tuple[int | None, ...] | None,
) -> None:
    places = ("promotedToOwnHome", "promotedToSharedHome", "promotedToRecommended")
    hub: dict[str, Any] = {
        "identifier": "custom.collection.1.40",
        **{place: bool(on) for place, on in zip(places, shown, strict=True)},
    }
    plex.routes |= {"*": answer(), MANAGE: answer(_hubs(hub))}

    await plex.provider.collections.update_details("40", "1:1", details(**wanted))

    sent = _params(plex, "PUT", f"{MANAGE}/custom.collection.1.40")
    assert sent == (
        []
        if written is None
        else [
            {
                place: str(on)
                for place, on in zip(places, written, strict=True)
                if on is not None
            }
        ]
    )


async def test_a_rename_clears_the_orphaned_tag_when_no_collection_holds_it(
    plex: Plex, caplog: pytest.LogCaptureFixture
) -> None:
    held = [{"ratingKey": "40", "title": "Old"}]
    optimized = False

    def edit(_request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200 if optimized else 409)

    def optimize(_request: httpx2.Request) -> httpx2.Response:
        nonlocal optimized
        optimized = True
        return httpx2.Response(200)

    def listed(request: httpx2.Request) -> httpx2.Response:
        return plex_rows(*held)(request)

    plex.routes |= {
        "*": answer(),
        FIELDS: edit,
        "/library/sections/1/collections": listed,
        "/library/optimize": optimize,
        MANAGE: answer(_hubs()),
    }
    rename = partial(plex.provider.collections.update_details, "40", "1:1", details())

    await rename()

    assert ("PUT", "/library/optimize") in plex.writes
    # The orphaned tag's conflict is expected, so no request is logged as failed.
    assert "request failed" not in caplog.text

    # Another live collection holding the title is a real conflict, not an orphan.
    optimized = False
    held.append({"ratingKey": "41", "title": "Saga"})
    with pytest.raises(MediaServerError, match="HTTP 409"):
        await rename()


@pytest.mark.parametrize(
    ("shown", "moves"),
    [
        (["a", "b", "recent"], []),
        (["recent", "a", "b"], [("a", None), ("b", "a")]),
        (["a", "c", "b"], [("b", "a")]),
        # A row Plex does not list yet is moved all the same, and fails there.
        (["b"], [("a", None)]),
    ],
)
async def test_only_home_rows_out_of_their_place_move(
    plex: Plex, shown: list[str], moves: list[tuple[str, str | None]]
) -> None:
    hubs = [{"identifier": f"custom.collection.1.{key}"} for key in shown]
    plex.routes |= {"*": answer(), MANAGE: answer(_hubs(*hubs))}

    await _smart(plex).order_hubs("1:1", [])
    assert plex.sent() == []
    await _smart(plex).order_hubs("1:1", ["a", "b"])

    assert [
        (plex.path(request).split(".")[-1], request.url.params.get("after"))
        for request in plex.requests
        if request.method == "PUT"
    ] == [
        (f"{key}/move", after and f"custom.collection.1.{after}")
        for key, after in moves
    ]


async def test_a_label_joins_the_labels_items_already_have(plex: Plex) -> None:
    plex.routes[FIELDS] = answer()
    label = "overture:mdblist:a/b"

    await _smart(plex).sync_labels(
        "1:1",
        MediaType.MOVIE,
        label,
        add={
            "m1": [],
            "m2": ["Kids"],
            "m3": [],
            "m4": ["kids", "Overture:mdblist:a/b"],
        },
        remove_ids=[],
    )
    await _smart(plex).sync_labels(
        "1:1", MediaType.MOVIE, label, add={}, remove_ids=["m9"]
    )

    # Plex replaces an item's labels with those it is sent.
    assert [
        (edit["id"], {key: value for key, value in edit.items() if "tag" in key})
        for edit in _params(plex, "PUT", FIELDS)
    ] == [
        ("m1,m3", {"label[0].tag.tag": label}),
        ("m2", {"label[0].tag.tag": "Kids", "label[1].tag.tag": label}),
        ("m4", {"label[0].tag.tag": "kids", "label[1].tag.tag": label}),
        ("m9", {"label[].tag.tag-": label}),
    ]


@pytest.mark.parametrize(
    ("field", "rows", "expected"),
    [
        # Plex matches only decoded values; studios arrive encoded twice.
        (
            "studio",
            [
                ("01%2520Start%2520Films", "01 Start Films"),
                ("16%2B", "16+"),
                ("42", "Action"),
            ],
            [
                ("01 Start Films", "01 Start Films"),
                ("16+", "16+"),
                ("42", "Action"),
            ],
        ),
        # Streams are named as synced items hold them.
        (
            "audioCodec",
            [("dca", "dca"), ("aac", "aac")],
            [("dca", "DTS"), ("aac", "AAC")],
        ),
        (
            "episode.audioLayout",
            [("5.1", "5.1"), ("5.1(side)", "5.1(side)")],
            [("5.1", "5.1"), ("5.1(side)", "5.1")],
        ),
        (
            "subtitleLanguage",
            [
                ("en-GB", "English (UK)"),
                ("da", "Dansk"),
                ("nb", "Norsk bokmål"),
                ("nn", "Norsk nynorsk"),
                ("und", "Unknown"),
            ],
            [
                ("en-GB", "English"),
                ("da", "Danish"),
                ("nb", "Norwegian"),
                ("nn", "Norwegian"),
            ],
        ),
    ],
)
async def test_filter_values_are_listed_by_the_keys_plex_matches(
    plex: Plex,
    field: str,
    rows: list[tuple[str, str]],
    expected: list[tuple[str, str]],
) -> None:
    name = field.removeprefix("episode.")
    path = f"/library/sections/1/{name}"
    plex.routes[path] = plex_rows(
        *({"key": key, "title": title} for key, title in rows), key="Directory"
    )

    choices = await _smart(plex).filter_choices("1:1", MediaType.MOVIE, field)

    assert choices == expected
    # Show sections list an episode field's values among their episodes.
    assert _params(plex, "GET", path) == [{"type": "1" if name == field else "4"}]


async def test_collections_are_filtered_by_index_and_named_by_rating_key(
    plex: Plex,
) -> None:
    plex.routes["/library/sections/1/collections"] = plex_rows(
        {"ratingKey": "c1", "title": "BFI Greats", "index": 7},
        {"ratingKey": "c2", "title": "Unwatched", "index": 8, "smart": "1"},
    )

    choices = await _smart(plex).filter_choices("1:1", MediaType.MOVIE, "collection")

    assert choices == [("7", "c1")]


async def test_an_item_names_the_filter_keys_of_the_values_it_holds(
    plex: Plex,
) -> None:
    # Plex lists an item's actors as its roles, each with the filter selecting it.
    roles = [
        {"id": 95049, "filter": "actor=95049", "tag": "Bess Flowers"},
        {"id": 1, "tag": "No filter"},
    ]
    plex.routes |= {
        "/library/metadata/7": plex_rows({"ratingKey": "7", "Role": roles}),
        "/library/metadata/8": plex_rows(),
    }
    smart = _smart(plex)

    assert await smart.item_filter_choices("7", "actor") == [("95049", "Bess Flowers")]
    assert await smart.item_filter_choices("8", "genre") == []


async def test_a_collection_shows_the_image_plex_lists(plex: Plex) -> None:
    # A generated poster exists only as a composite; the metadata thumb is 404.
    composite = f"{URL}/library/collections/9/composite/5?width=400"

    image = await plex.provider.collection_image_url(
        "9", ArtType.POSTER, None, current_url=composite
    )

    assert image == composite
